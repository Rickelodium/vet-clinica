import asyncio
import calendar
import hmac
import logging
import math
import os
import queue
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterator, List, Optional
import bcrypt
import pymysql
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("vetslan")

ASSET_VERSION = "1.5.3"

PRECIO_PAGO_UNICO = 1600
PRECIO_MATRICULA = 1600
PRECIO_SOCIO_MENSUAL = 450
DESCUENTO_SOCIO_ANUAL_PCT = 20
PRECIO_SOCIO_ANUAL_MENSUAL = int(round(PRECIO_SOCIO_MENSUAL * (100 - DESCUENTO_SOCIO_ANUAL_PCT) / 100))  # 360 (referencia mensual del anual)
AHORRO_SOCIO_ANUAL_MENSUAL = PRECIO_SOCIO_MENSUAL - PRECIO_SOCIO_ANUAL_MENSUAL  # 90
PRECIO_SOCIO_ANUAL_SIN_DESC = PRECIO_SOCIO_MENSUAL * 12  # 5400
PRECIO_SOCIO_ANUAL_CONTADO = PRECIO_SOCIO_ANUAL_MENSUAL * 12  # 4320
AHORRO_SOCIO_ANUAL_CONTADO = PRECIO_SOCIO_ANUAL_SIN_DESC - PRECIO_SOCIO_ANUAL_CONTADO  # 1080
DESCUENTO_SOCIO_TIENDA_PCT = 10
DESCUENTO_ANUAL_CIRUGIA_PCT = 15
DESCUENTO_ANUAL_URGENCIA_PCT = 50
DIAS_COBERTURA_MENSUAL = 30
DIAS_COBERTURA_ANUAL = 365
DIAS_TOLERANCIA_ANUAL = 15
DIAS_BAJA_IMPAGO = 60
DIAS_CARENCIA_SOCIO = 30
PERMANENCIA_MINIMA_MESES = 6
DIA_TOLERANCIA_MES_SIGUIENTE = 15

TIPOS_PLAN_OFERTADOS = ("PAGO_UNICO", "SOCIO", "SOCIO_ANUAL_CONTADO")
TIPOS_PLAN_VALIDOS = ("PAGO_UNICO", "SOCIO", "SOCIO_ANUAL_CONTADO", "SOCIO_ANUAL_MENSUAL")
TIPOS_SOCIO = ("SOCIO", "SOCIO_ANUAL_CONTADO", "SOCIO_ANUAL_MENSUAL")
TIPOS_SUMINISTRO_VET = ("Inyección", "Pastillas", "Cirugía", "Urgencia", "Otro")
CATEGORIAS_MOSTRADOR = ("Alimento", "Juguetes", "Accesorios")

NOMBRES_PLAN = {
    "PAGO_UNICO": "Consulta Particular (Sin afiliación)",
    "SOCIO": "Socio Mensual",
    "SOCIO_ANUAL_CONTADO": "Socio Anual Premium (Contado 20% OFF)",
    "SOCIO_ANUAL_MENSUAL": "Socio Anual Mensual (Plan anterior)",
}

BACKUP_DIR = os.getenv("BACKUP_DIR", "/app/backups")
MAX_RESTORE_BYTES = 50 * 1024 * 1024  # 50 MB máximo para subir archivo .sql
_restore_lock = threading.Lock()
_SQL_BLOQUEADO_RE = re.compile(
    r"\b(INTO\s+OUTFILE|INTO\s+DUMPFILE|LOAD\s+DATA|LOAD_FILE\s*\(|DROP\s+DATABASE|CREATE\s+DATABASE|CREATE\s+USER|ALTER\s+USER|GRANT\s+|REVOKE\s+|SHUTDOWN\b|INSTALL\s+PLUGIN)\b",
    re.IGNORECASE,
)
_TABLAS_CLAVE_VETSLAN = ("usuarios", "propietarios", "pacientes")
USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,50}$")
EQUIPO_RE = re.compile(r"^PC-[0-9A-F]{4,8}$")
HORA_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

LOGIN_MAX_INTENTOS_USUARIO = 5
LOGIN_MAX_INTENTOS_IP = 15
LOGIN_VENTANA_SEGUNDOS = 300
_intentos_login_usuario: dict[tuple[str, str], list[float]] = {}
_intentos_login_ip: dict[str, list[float]] = {}

SECRET_KEY_PLACEHOLDER = "clave-temporal-cambiar-en-env"

BASE_DIR = Path(__file__).resolve().parent          # .../app
PROJECT_DIR = BASE_DIR.parent                        # raíz del proyecto
SCHEMA_FILE = PROJECT_DIR / "db" / "schema.sql"


def _password_db() -> bytes:
    """Devuelve la contraseña de la BD como bytes UTF-8.

    pymysql codifica las contraseñas `str` con latin-1, mientras que MariaDB
    las guarda interpretadas según el charset de la conexión (utf8mb4). Con
    una contraseña no-ASCII (por ejemplo 'ñ') ambos hashes difieren y el
    servidor responde 1045 "Access denied for user ...". Pasando los bytes
    UTF-8 explícitamente el hash coincide con el almacenado.
    """
    password = os.getenv("DB_PASSWORD", "")
    if isinstance(password, str):
        return password.encode("utf-8")
    return password


def _obtener_secret_key() -> str:
    clave = os.getenv("SECRET_KEY", "").strip()
    if not clave or clave == SECRET_KEY_PLACEHOLDER:
        raise RuntimeError(
            "SECRET_KEY no está configurada o usa el valor por defecto inseguro. "
            "Define una SECRET_KEY segura en el archivo .env antes de iniciar."
        )
    if len(clave) < 32:
        logger.warning(
            "SECRET_KEY tiene menos de 32 caracteres (%d). "
            "Se recomienda generar una clave de al menos 32 caracteres en .env.",
            len(clave),
        )
    return clave


class PoolConexionesMySQL:
    """Pool liviano y thread-safe sobre PyMySQL sin dependencias externas."""

    def __init__(self, max_size: int = 16, max_intentos: int = 15, espera_inicial: float = 2.0):
        self._max_size = max_size
        self._max_intentos = max_intentos
        self._espera_inicial = espera_inicial
        self._pool: queue.LifoQueue[pymysql.connections.Connection] = queue.LifoQueue(maxsize=max_size)

    def _crear_conexion(self) -> pymysql.connections.Connection:
        """Abre una conexión reintentando.

        Hace falta reintentar porque `depends_on: condition: service_healthy`
        no es respetado por podman-compose (lo traduce a --requires, que solo
        ordena el arranque), de modo que la app puede iniciar antes de que
        MariaDB acepte conexiones.
        """
        ultimo_error: Optional[Exception] = None
        for intento in range(1, self._max_intentos + 1):
            try:
                return pymysql.connect(
                    host=os.getenv("DB_HOST", "db"),
                    port=int(os.getenv("DB_PORT", "3306")),
                    user=os.getenv("DB_USER"),
                    password=_password_db(),
                    database=os.getenv("DB_NAME"),
                    charset="utf8mb4",
                    cursorclass=pymysql.cursors.DictCursor,
                    connect_timeout=10,
                    read_timeout=60,
                    write_timeout=60,
                    autocommit=False,
                )
            except pymysql.err.OperationalError as exc:
                ultimo_error = exc
                codigo = exc.args[0] if exc.args else None
                if codigo == 1045:
                    # Desfase de credenciales: reintentar no va a ayudar.
                    raise RuntimeError(
                        "Acceso denegado (1045) a la base de datos para el usuario "
                        f"'{os.getenv('DB_USER', '?')}'. La contraseña del archivo .env "
                        "no coincide con la guardada en el volumen existente.\n"
                        "Solución: ejecuta  scripts/resync-credenciales.sh  para "
                        "re-sincronizarla, o verifica que DB_PASSWORD en .env sea la "
                        "misma que se usó al crear el volumen por primera vez."
                    ) from exc
                logger.warning(
                    "Conexión a la BD fallida (intento %d/%d): %s",
                    intento, self._max_intentos, exc,
                )
                time.sleep(min(self._espera_inicial * intento, 10))
        raise RuntimeError(
            f"No se pudo conectar con la base de datos tras {self._max_intentos} intentos: {ultimo_error}"
        )

    def adquirir(self) -> pymysql.connections.Connection:
        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                return self._crear_conexion()
            try:
                conn.ping(reconnect=True)
                return conn
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass

    def devolver(self, conn: pymysql.connections.Connection, rota: bool = False) -> None:
        if rota or not getattr(conn, "open", False):
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            conn.rollback()
            self._pool.put_nowait(conn)
        except queue.Full:
            try:
                conn.close()
            except Exception:
                pass
        except Exception:
            try:
                conn.close()
            except Exception:
                pass

    def cerrar_todas(self) -> None:
        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                break
            try:
                conn.close()
            except Exception:
                pass


_db_pool = PoolConexionesMySQL(max_size=int(os.getenv("DB_POOL_SIZE", "16")))


@contextmanager
def obtener_conexion() -> Iterator[pymysql.connections.Connection]:
    conn = _db_pool.adquirir()
    rota = False
    try:
        yield conn
    except Exception:
        rota = True
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        _db_pool.devolver(conn, rota=rota)


def obtener_ip(request: Request) -> str:
    # Priorizamos X-Real-IP (establecido por Nginx desde $remote_addr, no falsificable por el cliente)
    real_ip = request.headers.get("x-real-ip")
    if real_ip and real_ip.strip():
        return real_ip.strip()[:45]
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        partes = [p.strip() for p in forwarded.split(",") if p.strip()]
        if partes:
            return partes[-1][:45]
    return (request.client.host if request.client else "desconocida")[:45]


def obtener_equipo(request: Request) -> str:
    equipo_raw = getattr(request.state, "equipo_id", None) or request.cookies.get("vet_equipo") or ""
    equipo_id = equipo_raw if EQUIPO_RE.match(equipo_raw) else "PC-DESCONOCIDO"
    ua = request.headers.get("user-agent", "").lower()

    if "windows" in ua:
        so = "Windows"
    elif "android" in ua:
        so = "Android"
    elif "iphone" in ua or "ipad" in ua:
        so = "iOS"
    elif "mac os" in ua:
        so = "macOS"
    elif "linux" in ua:
        so = "Linux"
    else:
        so = "Otro SO"

    if "edg/" in ua:
        nav = "Edge"
    elif "firefox" in ua:
        nav = "Firefox"
    elif "chrome" in ua:
        nav = "Chrome"
    elif "safari" in ua:
        nav = "Safari"
    else:
        nav = "Navegador"

    return f"{equipo_id} ({so} / {nav})"[:120]


def registrar_auditoria(cursor, request: Request, user: dict, accion: str, detalle: str) -> None:
    cursor.execute(
        """INSERT INTO auditoria_logs (usuario, rol, accion, detalle, ip_origen, equipo)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (
            f"{user['nombre_completo']} ({user['username']})"[:150],
            user["rol"][:20],
            accion[:60],
            detalle,
            obtener_ip(request),
            obtener_equipo(request),
        ),
    )


def registrar_auditoria_anonima(cursor, request: Request, usuario_txt: str, rol: str, accion: str, detalle: str) -> None:
    cursor.execute(
        """INSERT INTO auditoria_logs (usuario, rol, accion, detalle, ip_origen, equipo)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (
            usuario_txt[:150],
            rol[:20],
            accion[:60],
            detalle,
            obtener_ip(request),
            obtener_equipo(request),
        ),
    )


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verificar_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def obtener_csrf_token(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not token or not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return token


def verificar_csrf(request: Request, csrf_token: str = Form("")) -> None:
    esperado = request.session.get("csrf_token")
    enviado = csrf_token or request.headers.get("x-csrf-token", "")
    if not esperado or not enviado or not hmac.compare_digest(str(esperado), str(enviado)):
        raise HTTPException(
            status_code=403,
            detail="Token de seguridad (CSRF) inválido o expirado. Recarga la página e intenta nuevamente.",
        )


def set_flash(request: Request, tipo: str, texto: str) -> None:
    request.session["flash"] = {"tipo": tipo, "texto": texto}


def pop_flash(request: Request) -> tuple[str, str]:
    flash = request.session.pop("flash", None)
    if not isinstance(flash, dict):
        return "", ""
    tipo = flash.get("tipo", "")
    texto = str(flash.get("texto", ""))
    if tipo == "error":
        return "", texto
    return texto, ""


def _purgar_intentos(registros: list[float], ahora_ts: float) -> list[float]:
    limite = ahora_ts - LOGIN_VENTANA_SEGUNDOS
    return [t for t in registros if t > limite]


def login_esta_bloqueado(ip: str, username: str) -> bool:
    ahora_ts = datetime.now().timestamp()
    clave_u = (ip, username.lower())
    intentos_u = _purgar_intentos(_intentos_login_usuario.get(clave_u, []), ahora_ts)
    if intentos_u:
        _intentos_login_usuario[clave_u] = intentos_u
    else:
        _intentos_login_usuario.pop(clave_u, None)

    intentos_ip = _purgar_intentos(_intentos_login_ip.get(ip, []), ahora_ts)
    if intentos_ip:
        _intentos_login_ip[ip] = intentos_ip
    else:
        _intentos_login_ip.pop(ip, None)

    return len(intentos_u) >= LOGIN_MAX_INTENTOS_USUARIO or len(intentos_ip) >= LOGIN_MAX_INTENTOS_IP


def registrar_intento_fallido(ip: str, username: str) -> None:
    ahora_ts = datetime.now().timestamp()
    clave_u = (ip, username.lower())
    lista_u = _purgar_intentos(_intentos_login_usuario.get(clave_u, []), ahora_ts)
    lista_u.append(ahora_ts)
    _intentos_login_usuario[clave_u] = lista_u

    lista_ip = _purgar_intentos(_intentos_login_ip.get(ip, []), ahora_ts)
    lista_ip.append(ahora_ts)
    _intentos_login_ip[ip] = lista_ip


def limpiar_intentos_usuario(ip: str, username: str) -> None:
    _intentos_login_usuario.pop((ip, username.lower()), None)


def _dia_15_mes_siguiente(fecha_base: date) -> date:
    if fecha_base.month == 12:
        return date(fecha_base.year + 1, 1, DIA_TOLERANCIA_MES_SIGUIENTE)
    return date(fecha_base.year, fecha_base.month + 1, DIA_TOLERANCIA_MES_SIGUIENTE)


def obtener_catalogo_planes() -> dict:
    return {
        "PAGO_UNICO": {
            "codigo": "PAGO_UNICO",
            "nombre": NOMBRES_PLAN["PAGO_UNICO"],
            "precio_lista": PRECIO_PAGO_UNICO,
            "descuento_pct": 0,
            "descuento_monto": 0,
            "precio_final": PRECIO_PAGO_UNICO,
            "cobertura": "Consulta particular aislada (sin afiliación ni compromiso)",
            "beneficio_tienda": "Atención inmediata sin descuento de socio (0%)",
        },
        "SOCIO": {
            "codigo": "SOCIO",
            "nombre": NOMBRES_PLAN["SOCIO"],
            "precio_lista": PRECIO_SOCIO_MENSUAL,
            "descuento_pct": 0,
            "descuento_monto": 0,
            "precio_final": PRECIO_SOCIO_MENSUAL,
            "cobertura": (
                f"30 días + tolerancia hasta el 15 del mes siguiente · "
                f"Permanencia mín. {PERMANENCIA_MINIMA_MESES} meses · Carencia {DIAS_CARENCIA_SOCIO}d en consultas "
                f"(salvo matrícula ${PRECIO_MATRICULA:,})".replace(",", ".")
            ),
            "beneficio_tienda": "10% OFF en medicación, alimento y juguetes (sin bonif. en cirugías ni prioridad/bonif. en urgencias)",
        },
        "SOCIO_ANUAL_CONTADO": {
            "codigo": "SOCIO_ANUAL_CONTADO",
            "nombre": NOMBRES_PLAN["SOCIO_ANUAL_CONTADO"],
            "precio_lista": PRECIO_SOCIO_ANUAL_SIN_DESC,
            "descuento_pct": DESCUENTO_SOCIO_ANUAL_PCT,
            "descuento_monto": AHORRO_SOCIO_ANUAL_CONTADO,
            "precio_final": PRECIO_SOCIO_ANUAL_CONTADO,
            "cobertura": "12 meses (365 días) + 15d de tolerancia · SIN carencia (consulta cubierta desde el día 1)",
            "beneficio_tienda": (
                f"20% OFF anual (-$1.080) + 10% OFF tienda/medicación + "
                f"{DESCUENTO_ANUAL_CIRUGIA_PCT}% OFF cirugías + Prioridad y {DESCUENTO_ANUAL_URGENCIA_PCT}% OFF en urgencias"
            ),
        },
        "SOCIO_ANUAL_MENSUAL": {
            "codigo": "SOCIO_ANUAL_MENSUAL",
            "nombre": NOMBRES_PLAN["SOCIO_ANUAL_MENSUAL"],
            "precio_lista": PRECIO_SOCIO_MENSUAL,
            "descuento_pct": DESCUENTO_SOCIO_ANUAL_PCT,
            "descuento_monto": AHORRO_SOCIO_ANUAL_MENSUAL,
            "precio_final": PRECIO_SOCIO_ANUAL_MENSUAL,
            "cobertura": "30 días + tolerancia hasta el 15 del mes siguiente",
            "beneficio_tienda": "10% OFF en medicación, alimento y juguetes",
        },
    }


def calcular_estado_plan(
    tipo_cliente: str,
    fecha_ultimo_pago: date,
    hoy: Optional[date] = None,
    fecha_alta_socio: Optional[date] = None,
    sin_carencia: bool = False,
) -> dict:
    """Calcula estado del plan, carencia de 30d en socios nuevos, tolerancia hasta el 15, baja a los 60d, deuda y descuentos."""
    hoy = hoy or date.today()
    if isinstance(fecha_ultimo_pago, datetime):
        fecha_ultimo_pago = fecha_ultimo_pago.date()
    if isinstance(fecha_alta_socio, datetime):
        fecha_alta_socio = fecha_alta_socio.date()

    tipo = tipo_cliente if tipo_cliente in TIPOS_PLAN_VALIDOS else "PAGO_UNICO"
    catalogo = obtener_catalogo_planes()
    info_plan = catalogo[tipo]
    dias_desde_pago = (hoy - fecha_ultimo_pago).days

    if tipo == "PAGO_UNICO":
        return {
            "tipo_cliente": tipo,
            "plan_nombre": info_plan["nombre"],
            "es_socio": False,
            "es_anual": False,
            "estado": "PARTICULAR",
            "tarifa": PRECIO_PAGO_UNICO,
            "cuota_mensual": PRECIO_PAGO_UNICO,
            "fecha_ultimo_pago": fecha_ultimo_pago,
            "fin_cobertura": None,
            "fin_tolerancia": None,
            "fecha_baja": None,
            "dias_desde_pago": dias_desde_pago,
            "dias_restantes": 0,
            "dias_tolerancia_restantes": 0,
            "dias_para_baja": None,
            "en_carencia": False,
            "dias_carencia_restantes": 0,
            "fecha_fin_carencia": None,
            "sin_carencia": True,
            "es_reciente_30d": 0 <= dias_desde_pago <= 30,
            "tiene_descuento_tienda": False,
            "descuento_tienda_pct": 0,
            "tiene_descuento_cirugia": False,
            "descuento_cirugia_pct": 0,
            "tiene_beneficio_urgencia": False,
            "descuento_urgencia_pct": 0,
            "prioridad_urgencia": False,
            "cuotas_adeudadas": 0,
            "monto_deuda": 0,
            "monto_mes_curso": PRECIO_PAGO_UNICO,
            "monto_reactivar": PRECIO_PAGO_UNICO,
            "saldo_pendiente": 0,
            "necesita_aviso": False,
            "orden_aviso": 9,
        }

    if tipo == "SOCIO_ANUAL_CONTADO":
        fin_cobertura = fecha_ultimo_pago + timedelta(days=DIAS_COBERTURA_ANUAL)
        fin_tolerancia = fin_cobertura + timedelta(days=DIAS_TOLERANCIA_ANUAL)
        fecha_baja = fin_cobertura + timedelta(days=DIAS_BAJA_IMPAGO)
        dias_restantes = (fin_cobertura - hoy).days
        dias_tolerancia_restantes = (fin_tolerancia - hoy).days
        dias_para_baja = max(0, (fecha_baja - hoy).days)

        if hoy <= fin_cobertura:
            estado = "AL_DIA"
            tiene_desc = True
            cuotas_adeudadas = 0
            monto_deuda = 0
            saldo_pendiente = 0
            necesita_aviso = dias_restantes <= 15
            orden_aviso = 4
        elif hoy <= fin_tolerancia:
            estado = "TOLERANCIA"
            tiene_desc = True
            cuotas_adeudadas = 0
            monto_deuda = 0
            saldo_pendiente = 0
            necesita_aviso = True
            orden_aviso = 3
        elif hoy < fecha_baja:
            estado = "MOROSO"
            tiene_desc = False
            cuotas_adeudadas = 1
            monto_deuda = PRECIO_SOCIO_ANUAL_MENSUAL
            saldo_pendiente = PRECIO_SOCIO_ANUAL_CONTADO
            necesita_aviso = True
            orden_aviso = 2
        else:
            estado = "BAJA"
            tiene_desc = False
            dias_vencido = max(DIAS_BAJA_IMPAGO, (hoy - fin_cobertura).days)
            cuotas_adeudadas = max(1, (dias_vencido // DIAS_COBERTURA_MENSUAL) - 1)
            monto_deuda = cuotas_adeudadas * PRECIO_SOCIO_ANUAL_MENSUAL
            saldo_pendiente = monto_deuda + PRECIO_SOCIO_ANUAL_CONTADO
            necesita_aviso = True
            orden_aviso = 1

        return {
            "tipo_cliente": tipo,
            "plan_nombre": info_plan["nombre"],
            "es_socio": True,
            "es_anual": True,
            "estado": estado,
            "tarifa": PRECIO_SOCIO_ANUAL_CONTADO,
            "cuota_mensual": PRECIO_SOCIO_ANUAL_MENSUAL,
            "fecha_ultimo_pago": fecha_ultimo_pago,
            "fin_cobertura": fin_cobertura,
            "fin_tolerancia": fin_tolerancia,
            "fecha_baja": fecha_baja,
            "dias_desde_pago": dias_desde_pago,
            "dias_restantes": dias_restantes,
            "dias_tolerancia_restantes": max(0, dias_tolerancia_restantes),
            "dias_para_baja": dias_para_baja,
            "en_carencia": False,
            "dias_carencia_restantes": 0,
            "fecha_fin_carencia": None,
            "sin_carencia": True,
            "es_reciente_30d": False,
            "tiene_descuento_tienda": tiene_desc,
            "descuento_tienda_pct": DESCUENTO_SOCIO_TIENDA_PCT if tiene_desc else 0,
            "tiene_descuento_cirugia": tiene_desc,
            "descuento_cirugia_pct": DESCUENTO_ANUAL_CIRUGIA_PCT if tiene_desc else 0,
            "tiene_beneficio_urgencia": tiene_desc,
            "descuento_urgencia_pct": DESCUENTO_ANUAL_URGENCIA_PCT if tiene_desc else 0,
            "prioridad_urgencia": tiene_desc,
            "cuotas_adeudadas": cuotas_adeudadas,
            "monto_deuda": monto_deuda,
            "monto_mes_curso": PRECIO_SOCIO_ANUAL_CONTADO,
            "monto_reactivar": monto_deuda + PRECIO_SOCIO_ANUAL_CONTADO,
            "saldo_pendiente": saldo_pendiente,
            "necesita_aviso": necesita_aviso,
            "orden_aviso": orden_aviso,
        }

    # Socio Mensual ($450) (o plan anterior SOCIO_ANUAL_MENSUAL si existía en BD)
    cuota = PRECIO_SOCIO_ANUAL_MENSUAL if tipo == "SOCIO_ANUAL_MENSUAL" else PRECIO_SOCIO_MENSUAL
    fin_cobertura = fecha_ultimo_pago + timedelta(days=DIAS_COBERTURA_MENSUAL)
    fin_tolerancia = max(fin_cobertura, _dia_15_mes_siguiente(fecha_ultimo_pago))
    fecha_baja = fecha_ultimo_pago + timedelta(days=DIAS_BAJA_IMPAGO)
    dias_restantes = (fin_cobertura - hoy).days
    dias_tolerancia_restantes = (fin_tolerancia - hoy).days
    dias_para_baja = max(0, (fecha_baja - hoy).days)

    if hoy <= fin_cobertura:
        estado = "AL_DIA"
        tiene_desc = True
        cuotas_adeudadas = 0
        monto_deuda = 0
        saldo_pendiente = 0
        necesita_aviso = dias_restantes <= 5
        orden_aviso = 4
    elif hoy <= fin_tolerancia:
        estado = "TOLERANCIA"
        tiene_desc = True
        cuotas_adeudadas = 0
        monto_deuda = 0
        saldo_pendiente = 0
        necesita_aviso = True
        orden_aviso = 3
    elif dias_desde_pago < DIAS_BAJA_IMPAGO:
        estado = "MOROSO"
        tiene_desc = False
        cuotas_adeudadas = 1
        monto_deuda = cuota
        saldo_pendiente = cuota
        necesita_aviso = True
        orden_aviso = 2
    else:
        estado = "BAJA"
        tiene_desc = False
        meses_sin_pago = max(2, dias_desde_pago // DIAS_COBERTURA_MENSUAL)
        cuotas_adeudadas = max(1, meses_sin_pago - 1)
        monto_deuda = cuotas_adeudadas * cuota
        saldo_pendiente = monto_deuda + cuota
        necesita_aviso = True
        orden_aviso = 1

    # Carencia de 30 días en consultas para altas nuevas de Socio Mensual (salvo matrícula o anual)
    en_carencia = False
    dias_carencia_restantes = 0
    fecha_fin_carencia = None
    if not bool(sin_carencia) and fecha_alta_socio is not None and estado in ("AL_DIA", "TOLERANCIA"):
        fecha_fin_carencia = fecha_alta_socio + timedelta(days=DIAS_CARENCIA_SOCIO)
        if hoy < fecha_fin_carencia:
            en_carencia = True
            dias_carencia_restantes = (fecha_fin_carencia - hoy).days

    return {
        "tipo_cliente": tipo,
        "plan_nombre": info_plan["nombre"],
        "es_socio": True,
        "es_anual": False,
        "estado": estado,
        "tarifa": cuota,
        "cuota_mensual": cuota,
        "fecha_ultimo_pago": fecha_ultimo_pago,
        "fin_cobertura": fin_cobertura,
        "fin_tolerancia": fin_tolerancia,
        "fecha_baja": fecha_baja,
        "dias_desde_pago": dias_desde_pago,
        "dias_restantes": dias_restantes,
        "dias_tolerancia_restantes": max(0, dias_tolerancia_restantes),
        "dias_para_baja": dias_para_baja,
        "en_carencia": en_carencia,
        "dias_carencia_restantes": dias_carencia_restantes,
        "fecha_fin_carencia": fecha_fin_carencia,
        "sin_carencia": bool(sin_carencia) or not en_carencia,
        "es_reciente_30d": False,
        "tiene_descuento_tienda": tiene_desc,
        "descuento_tienda_pct": DESCUENTO_SOCIO_TIENDA_PCT if tiene_desc else 0,
        "tiene_descuento_cirugia": False,
        "descuento_cirugia_pct": 0,
        "tiene_beneficio_urgencia": False,
        "descuento_urgencia_pct": 0,
        "prioridad_urgencia": False,
        "cuotas_adeudadas": cuotas_adeudadas,
        "monto_deuda": monto_deuda,
        "monto_mes_curso": cuota,
        "monto_reactivar": monto_deuda + cuota,
        "saldo_pendiente": saldo_pendiente,
        "necesita_aviso": necesita_aviso,
        "orden_aviso": orden_aviso,
    }


def calcular_cobro_plan(
    plan_actual: Optional[dict],
    nuevo_tipo: str,
    es_alta: bool = False,
    incluir_matricula: bool = False,
) -> dict:
    """Calcula monto del plan, descuento anual, matrícula opcional (elimina carencia) y deuda si estaba en baja."""
    tipo = nuevo_tipo if nuevo_tipo in TIPOS_PLAN_VALIDOS else "PAGO_UNICO"
    info_nuevo = obtener_catalogo_planes()[tipo]

    cuotas_deuda = 0
    monto_deuda = 0
    if es_alta:
        tipo_movimiento = "ALTA"
    elif plan_actual and plan_actual["estado"] == "BAJA" and tipo in TIPOS_SOCIO:
        tipo_movimiento = "REACTIVACION"
        cuotas_deuda = int(plan_actual["cuotas_adeudadas"])
        monto_deuda = int(plan_actual["monto_deuda"])
    else:
        tipo_movimiento = "RENOVACION"

    monto_plan = int(info_nuevo["precio_final"])
    descuento_pct = int(info_nuevo["descuento_pct"])
    descuento_monto = int(info_nuevo["descuento_monto"])
    aplica_matricula = bool(incluir_matricula) and tipo == "SOCIO" and (
        es_alta or not plan_actual or not plan_actual["es_socio"] or plan_actual.get("en_carencia", False)
    )
    monto_matricula = PRECIO_MATRICULA if aplica_matricula else 0
    monto_total = monto_deuda + monto_plan + monto_matricula

    return {
        "tipo_movimiento": tipo_movimiento,
        "tipo_cliente": tipo,
        "plan_nombre": info_nuevo["nombre"],
        "cuotas_deuda": cuotas_deuda,
        "monto_deuda": monto_deuda,
        "monto_plan": monto_plan,
        "monto_matricula": monto_matricula,
        "descuento_pct": descuento_pct,
        "descuento_monto": descuento_monto,
        "monto_total": monto_total,
    }


def obtener_descuento_por_rubro(plan: dict, tipo_item: str) -> tuple[int, str]:
    """Devuelve (porcentaje, etiqueta) según el rubro y el plan del propietario.
    Cirugía (15% OFF) y Urgencia (50% OFF + prioridad) son exclusivos de Socio Anual Contado activo."""
    if tipo_item == "Cirugía":
        if plan.get("tiene_descuento_cirugia"):
            return DESCUENTO_ANUAL_CIRUGIA_PCT, f"Bonif. Socio Anual — Cirugía {DESCUENTO_ANUAL_CIRUGIA_PCT}%"
        return 0, "Sin bonificación en cirugías (exclusivo Socio Anual Contado)"
    if tipo_item == "Urgencia":
        if plan.get("tiene_beneficio_urgencia"):
            return DESCUENTO_ANUAL_URGENCIA_PCT, f"Bonif. Socio Anual — Urgencia {DESCUENTO_ANUAL_URGENCIA_PCT}%"
        return 0, "Sin bonificación en urgencias (exclusivo Socio Anual Contado)"
    if plan.get("tiene_descuento_tienda"):
        return DESCUENTO_SOCIO_TIENDA_PCT, f"Desc. Socio {DESCUENTO_SOCIO_TIENDA_PCT}%"
    return 0, "Sin descuento de socio (0%)"


def calcular_precio_con_descuento_socio(
    precio_lista: float,
    tiene_descuento_socio: bool = False,
    descuento_pct_override: Optional[int] = None,
) -> dict:
    lista_r = round(float(precio_lista), 2)
    if descuento_pct_override is not None:
        pct = max(0, min(100, int(descuento_pct_override)))
    else:
        pct = DESCUENTO_SOCIO_TIENDA_PCT if tiene_descuento_socio else 0
    desc_monto = round(lista_r * pct / 100.0, 2)
    total = round(lista_r - desc_monto, 2)
    return {
        "precio_lista": lista_r,
        "descuento_pct": pct,
        "descuento_monto": desc_monto,
        "monto_final": total,
    }


def parsear_peso_kg(peso_kg: Optional[str]) -> Optional[float]:
    if not peso_kg or not peso_kg.strip():
        return None
    normalizado = peso_kg.strip().replace(",", ".")
    try:
        valor = float(normalizado)
    except ValueError:
        raise HTTPException(status_code=400, detail="Peso inválido. Ingresa un número válido (ej: 12.5).")
    if not math.isfinite(valor) or valor <= 0 or valor >= 1000:
        raise HTTPException(status_code=400, detail="El peso debe ser mayor a 0 y menor a 1000 kg.")
    return round(valor, 2)


def _columna_existe(cursor, tabla: str, columna: str) -> bool:
    cursor.execute(
        """SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s LIMIT 1""",
        (tabla, columna),
    )
    return cursor.fetchone() is not None


def _indice_existe(cursor, tabla: str, indice: str) -> bool:
    cursor.execute(
        """SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND INDEX_NAME = %s LIMIT 1""",
        (tabla, indice),
    )
    return cursor.fetchone() is not None


def _tipo_columna(cursor, tabla: str, columna: str) -> str:
    cursor.execute(
        """SELECT DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s LIMIT 1""",
        (tabla, columna),
    )
    fila = cursor.fetchone()
    return str(fila["DATA_TYPE"]).lower() if fila else ""


def _ejecutar_script_sql(cursor, ruta: Path) -> int:
    """Ejecuta un .sql dividiéndolo por ';' (los scripts del proyecto son
    sentencias simples, sin procedimientos almacenados)."""
    if not ruta.is_file():
        logger.warning("No se encontró el script SQL %s", ruta)
        return 0
    texto = ruta.read_text(encoding="utf-8")
    # Se descartan las líneas de comentario antes de dividir: si no, el
    # primer bloque "-- comentario\nCREATE TABLE ..." quedaría con el
    # comentario pegado a la sentencia y MySQL lo rechazaría.
    lineas = [
        linea.split("--", 1)[0] if linea.lstrip().startswith("--") else linea
        for linea in texto.splitlines()
    ]
    ejecutadas = 0
    for bloque in "\n".join(lineas).split(";"):
        sentencia = bloque.strip()
        if not sentencia:
            continue
        cursor.execute(sentencia)
        ejecutadas += 1
    return ejecutadas


def inicializar_usuarios_por_defecto() -> None:
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
    except OSError as exc:
        logger.warning("No se pudo crear/verificar BACKUP_DIR (%s): %s", BACKUP_DIR, exc)

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            # El esquema base se (re)crea en cada arranque: la app no depende
            # de que el script de inicialización del volumen se haya aplicado.
            ejecutadas = _ejecutar_script_sql(cursor, SCHEMA_FILE)
            if ejecutadas:
                logger.info("Esquema base verificado (%d sentencias).", ejecutadas)

            if _tipo_columna(cursor, "usuarios", "rol") != "varchar":
                cursor.execute("ALTER TABLE usuarios MODIFY COLUMN rol VARCHAR(20) NOT NULL")

            if _tipo_columna(cursor, "propietarios", "tipo_cliente") != "varchar":
                cursor.execute("ALTER TABLE propietarios MODIFY COLUMN tipo_cliente VARCHAR(30) NOT NULL DEFAULT 'PAGO_UNICO'")

            if not _columna_existe(cursor, "propietarios", "fecha_alta_socio"):
                cursor.execute("ALTER TABLE propietarios ADD COLUMN fecha_alta_socio DATE NULL")
                cursor.execute(
                    """UPDATE propietarios
                       SET fecha_alta_socio = COALESCE(DATE(creado_en), fecha_ultimo_pago)
                       WHERE tipo_cliente != 'PAGO_UNICO' AND fecha_alta_socio IS NULL"""
                )

            if not _columna_existe(cursor, "propietarios", "sin_carencia"):
                cursor.execute("ALTER TABLE propietarios ADD COLUMN sin_carencia TINYINT(1) NOT NULL DEFAULT 0")
                # Los socios ya existentes antes de esta actualización mantienen sus derechos sin carencia
                cursor.execute("UPDATE propietarios SET sin_carencia = 1 WHERE tipo_cliente != 'PAGO_UNICO'")

            if not _columna_existe(cursor, "usuarios", "debe_cambiar_password"):
                cursor.execute("ALTER TABLE usuarios ADD COLUMN debe_cambiar_password TINYINT(1) NOT NULL DEFAULT 0")

            if not _columna_existe(cursor, "historias_clinicas", "alimento_racion"):
                cursor.execute("ALTER TABLE historias_clinicas ADD COLUMN alimento_racion VARCHAR(255) NULL")

            if not _indice_existe(cursor, "propietarios", "idx_fecha_ultimo_pago"):
                cursor.execute("ALTER TABLE propietarios ADD INDEX idx_fecha_ultimo_pago (fecha_ultimo_pago)")

            cursor.execute("SELECT id FROM usuarios WHERE rol = 'SUPERADMIN' LIMIT 1")
            if not cursor.fetchone():
                cursor.execute("SELECT id FROM usuarios WHERE username = 'admin' LIMIT 1")
                existente = cursor.fetchone()
                if existente:
                    cursor.execute(
                        "UPDATE usuarios SET password_hash = %s, rol = 'SUPERADMIN', activo = 1, debe_cambiar_password = 1 WHERE id = %s",
                        (hash_password("admin"), existente["id"]),
                    )
                else:
                    cursor.execute(
                        "INSERT INTO usuarios (username, password_hash, nombre_completo, rol, activo, debe_cambiar_password) VALUES (%s, %s, %s, %s, 1, 1)",
                        ("admin", hash_password("admin"), "Administrador del Sistema", "SUPERADMIN"),
                    )

            cursor.execute(
                """CREATE TABLE IF NOT EXISTS suministros_medicamentos (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    paciente_id INT NOT NULL,
                    tipo VARCHAR(30) NOT NULL,
                    medicamento VARCHAR(150) NOT NULL,
                    cantidad VARCHAR(80) NOT NULL,
                    veterinario_nombre VARCHAR(120) NOT NULL,
                    fecha_suministro DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    estado VARCHAR(20) NOT NULL DEFAULT 'PENDIENTE',
                    origen VARCHAR(20) NOT NULL DEFAULT 'CONSULTORIO',
                    precio_lista DECIMAL(10,2) NULL,
                    descuento_pct INT NOT NULL DEFAULT 0,
                    descuento_monto DECIMAL(10,2) NOT NULL DEFAULT 0.00,
                    monto DECIMAL(10,2) NULL,
                    fecha_cobro DATETIME NULL,
                    cobrado_por VARCHAR(120) NULL,
                    FOREIGN KEY (paciente_id) REFERENCES pacientes(id) ON DELETE RESTRICT,
                    INDEX idx_paciente_estado (paciente_id, estado),
                    INDEX idx_paciente_estado_fecha (paciente_id, estado, fecha_suministro)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
            )
            if not _columna_existe(cursor, "suministros_medicamentos", "origen"):
                cursor.execute("ALTER TABLE suministros_medicamentos ADD COLUMN origen VARCHAR(20) NOT NULL DEFAULT 'CONSULTORIO'")
            if not _columna_existe(cursor, "suministros_medicamentos", "precio_lista"):
                cursor.execute("ALTER TABLE suministros_medicamentos ADD COLUMN precio_lista DECIMAL(10,2) NULL")
            if not _columna_existe(cursor, "suministros_medicamentos", "descuento_pct"):
                cursor.execute("ALTER TABLE suministros_medicamentos ADD COLUMN descuento_pct INT NOT NULL DEFAULT 0")
            if not _columna_existe(cursor, "suministros_medicamentos", "descuento_monto"):
                cursor.execute("ALTER TABLE suministros_medicamentos ADD COLUMN descuento_monto DECIMAL(10,2) NOT NULL DEFAULT 0.00")
            if not _indice_existe(cursor, "suministros_medicamentos", "idx_paciente_estado_fecha"):
                cursor.execute(
                    "ALTER TABLE suministros_medicamentos ADD INDEX idx_paciente_estado_fecha (paciente_id, estado, fecha_suministro)"
                )

            cursor.execute(
                """CREATE TABLE IF NOT EXISTS pagos_planes (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    propietario_id INT NOT NULL,
                    paciente_id INT NULL,
                    tipo_movimiento VARCHAR(30) NOT NULL,
                    tipo_cliente VARCHAR(30) NOT NULL,
                    cuotas_deuda INT NOT NULL DEFAULT 0,
                    monto_deuda DECIMAL(10,2) NOT NULL DEFAULT 0.00,
                    monto_plan DECIMAL(10,2) NOT NULL DEFAULT 0.00,
                    descuento_pct INT NOT NULL DEFAULT 0,
                    descuento_monto DECIMAL(10,2) NOT NULL DEFAULT 0.00,
                    monto_total DECIMAL(10,2) NOT NULL,
                    fecha_pago DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    cobrado_por VARCHAR(120) NOT NULL,
                    detalle VARCHAR(255) NOT NULL DEFAULT '',
                    FOREIGN KEY (propietario_id) REFERENCES propietarios(id) ON DELETE RESTRICT,
                    INDEX idx_pagos_prop_fecha (propietario_id, fecha_pago)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
            )

            cursor.execute(
                """CREATE TABLE IF NOT EXISTS auditoria_logs (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    usuario VARCHAR(150) NOT NULL,
                    rol VARCHAR(20) NOT NULL,
                    accion VARCHAR(60) NOT NULL,
                    detalle TEXT NOT NULL,
                    ip_origen VARCHAR(45) NULL,
                    equipo VARCHAR(120) NULL,
                    INDEX idx_fecha (fecha),
                    INDEX idx_accion (accion)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
            )
            if not _columna_existe(cursor, "auditoria_logs", "equipo"):
                cursor.execute("ALTER TABLE auditoria_logs ADD COLUMN equipo VARCHAR(120) NULL")

            cursor.execute(
                """CREATE TABLE IF NOT EXISTS config_respaldos (
                    id INT PRIMARY KEY DEFAULT 1,
                    activo TINYINT(1) NOT NULL DEFAULT 0,
                    frecuencia VARCHAR(20) NOT NULL DEFAULT 'DIARIO',
                    fecha_programada DATE NULL,
                    hora_programada VARCHAR(5) NOT NULL DEFAULT '23:00',
                    ultimo_respaldo DATETIME NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
            )
            cursor.execute(
                "INSERT IGNORE INTO config_respaldos (id, activo, frecuencia, hora_programada) VALUES (1, 0, 'DIARIO', '23:00')"
            )
        conn.commit()


def _escapar_identificador(nombre: str) -> str:
    return "`" + nombre.replace("`", "``") + "`"


def generar_sql_respaldo_chunks(batch_size: int = 200) -> Iterator[str]:
    """Genera un volcado SQL consistente por chunks para no saturar la RAM."""
    yield f"-- Respaldo VetsLAN generado el {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
    yield "SET NAMES utf8mb4;\n"
    yield "SET FOREIGN_KEY_CHECKS=0;\n\n"

    conn = _db_pool._crear_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            cursor.execute("SHOW FULL TABLES WHERE Table_type = 'BASE TABLE'")
            tablas = [list(r.values())[0] for r in cursor.fetchall()]

            for tabla in tablas:
                t_esc = _escapar_identificador(tabla)
                cursor.execute(f"SHOW CREATE TABLE {t_esc}")
                create_sql = cursor.fetchone()["Create Table"]
                yield f"DROP TABLE IF EXISTS {t_esc};\n"
                yield f"{create_sql};\n"

                with conn.cursor(pymysql.cursors.SSDictCursor) as ss_cursor:
                    ss_cursor.execute(f"SELECT * FROM {t_esc}")
                    lote = []
                    cols_sql = None
                    for fila in ss_cursor:
                        if cols_sql is None:
                            cols_sql = ", ".join(_escapar_identificador(c) for c in fila.keys())
                        vals_sql = ", ".join(conn.escape(v) for v in fila.values())
                        lote.append(f"({vals_sql})")
                        if len(lote) >= batch_size:
                            yield f"INSERT INTO {t_esc} ({cols_sql}) VALUES\n" + ",\n".join(lote) + ";\n"
                            lote.clear()
                    if lote and cols_sql is not None:
                        yield f"INSERT INTO {t_esc} ({cols_sql}) VALUES\n" + ",\n".join(lote) + ";\n"
                yield "\n"
        conn.commit()
    finally:
        conn.close()

    yield "SET FOREIGN_KEY_CHECKS=1;\n"


def _iterar_sentencias_sql(contenido: str) -> Iterator[str]:
    """Divide un volcado .sql en sentencias respetando comillas, backticks, escapes y comentarios."""
    buf: list[str] = []
    i = 0
    n = len(contenido)
    en_comilla: Optional[str] = None  # "'", '"', "`"

    while i < n:
        ch = contenido[i]

        if en_comilla is not None:
            buf.append(ch)
            if ch == "\\" and en_comilla != "`" and i + 1 < n:
                i += 1
                buf.append(contenido[i])
            elif ch == en_comilla:
                if i + 1 < n and contenido[i + 1] == en_comilla:
                    i += 1
                    buf.append(contenido[i])
                else:
                    en_comilla = None
            i += 1
            continue

        # Comentario de línea --
        if ch == "-" and i + 1 < n and contenido[i + 1] == "-" and (i + 2 == n or contenido[i + 2] in " \t\r\n"):
            while i < n and contenido[i] != "\n":
                i += 1
            continue

        # Comentario de línea #
        if ch == "#":
            while i < n and contenido[i] != "\n":
                i += 1
            continue

        # Comentario de bloque /* ... */ (conserva condicionales MySQL /*! ... */)
        if ch == "/" and i + 1 < n and contenido[i + 1] == "*":
            es_condicional = i + 2 < n and contenido[i + 2] == "!"
            fin = contenido.find("*/", i + 2)
            if fin == -1:
                if es_condicional:
                    buf.append(contenido[i:])
                break
            if es_condicional:
                buf.append(contenido[i : fin + 2])
            i = fin + 2
            continue

        if ch in ("'", '"', "`"):
            en_comilla = ch
            buf.append(ch)
            i += 1
            continue

        if ch == ";":
            stmt = "".join(buf).strip()
            buf.clear()
            if stmt:
                yield stmt
            i += 1
            continue

        buf.append(ch)
        i += 1

    resto = "".join(buf).strip()
    if resto:
        yield resto


def _sql_sin_cadenas(stmt: str) -> str:
    """Reemplaza literales entre comillas simples/dobles por espacios para inspección segura de comandos SQL."""
    out: list[str] = []
    i = 0
    n = len(stmt)
    en_comilla: Optional[str] = None
    while i < n:
        ch = stmt[i]
        if en_comilla is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == en_comilla:
                if i + 1 < n and stmt[i + 1] == en_comilla:
                    i += 2
                    continue
                en_comilla = None
            i += 1
            continue
        if ch in ("'", '"'):
            en_comilla = ch
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def validar_y_parsear_respaldo_sql(contenido_sql: str) -> list[str]:
    sentencias = list(_iterar_sentencias_sql(contenido_sql))
    if not sentencias:
        raise ValueError("El archivo .sql está vacío o no contiene sentencias válidas.")

    tablas_encontradas: set[str] = set()
    for stmt in sentencias:
        limpia = _sql_sin_cadenas(stmt)
        if _SQL_BLOQUEADO_RE.search(limpia):
            raise ValueError("El archivo contiene comandos SQL restringidos por seguridad.")
        if re.match(r"^\s*USE\s+", limpia, re.IGNORECASE):
            raise ValueError("El archivo no puede cambiar de base de datos (USE no permitido).")
        limpia_low = limpia.lower()
        for tabla in _TABLAS_CLAVE_VETSLAN:
            if (f"table `{tabla}`" in limpia_low or f"table {tabla}" in limpia_low
                    or f"into `{tabla}`" in limpia_low or f"into {tabla}" in limpia_low):
                tablas_encontradas.add(tabla)

    if not tablas_encontradas:
        raise ValueError(
            "El archivo no parece ser un respaldo válido de VetsLAN "
            "(no se detectaron tablas principales como usuarios, propietarios o pacientes)."
        )
    return sentencias


def guardar_respaldo_preventivo_sync() -> str:
    """Crea una copia de seguridad automática en BACKUP_DIR antes de restaurar."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    nombre_archivo = f"respaldo_pre_restauracion_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sql"
    ruta_final = os.path.join(BACKUP_DIR, nombre_archivo)
    ruta_tmp = f"{ruta_final}.tmp"
    try:
        with open(ruta_tmp, "w", encoding="utf-8") as f:
            for chunk in generar_sql_respaldo_chunks():
                f.write(chunk)
        os.replace(ruta_tmp, ruta_final)
    except Exception:
        if os.path.exists(ruta_tmp):
            try:
                os.remove(ruta_tmp)
            except OSError:
                pass
        raise
    return nombre_archivo


def restaurar_base_datos_sync(contenido_sql: str) -> tuple[int, str]:
    """Valida el volcado, guarda copia preventiva, restaura las tablas y ejecuta migraciones pendientes."""
    sentencias = validar_y_parsear_respaldo_sql(contenido_sql)

    with _restore_lock:
        respaldo_previo = guardar_respaldo_preventivo_sync()
        conn = _db_pool._crear_conexion()
        ejecutadas = 0
        try:
            with conn.cursor() as cursor:
                cursor.execute("SET FOREIGN_KEY_CHECKS=0")
                for idx, stmt in enumerate(sentencias, start=1):
                    try:
                        cursor.execute(stmt)
                        ejecutadas += 1
                    except Exception as exc:
                        raise RuntimeError(f"Error en sentencia SQL #{idx}: {exc}") from exc
                cursor.execute("SET FOREIGN_KEY_CHECKS=1")
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                with conn.cursor() as cursor:
                    cursor.execute("SET FOREIGN_KEY_CHECKS=1")
                conn.commit()
            except Exception:
                pass
            conn.close()
            _db_pool.cerrar_todas()

        # Re-ejecutar migraciones de esquema por si el respaldo restaurado era de una versión anterior
        inicializar_usuarios_por_defecto()
        return ejecutadas, respaldo_previo


def _ejecutar_respaldo_programado_sync() -> None:
    ahora = datetime.now()
    hora_actual = ahora.strftime("%H:%M")

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM config_respaldos WHERE id = 1")
            cfg = cursor.fetchone()
            if not cfg or not cfg["activo"] or cfg["hora_programada"] != hora_actual:
                return
            if cfg["ultimo_respaldo"] and cfg["ultimo_respaldo"].strftime("%Y-%m-%d %H:%M") == ahora.strftime("%Y-%m-%d %H:%M"):
                return

            freq = cfg["frecuencia"]
            f_prog = cfg["fecha_programada"]
            ultimo_dia_mes = calendar.monthrange(ahora.year, ahora.month)[1]
            dia_mensual_objetivo = min(f_prog.day, ultimo_dia_mes) if f_prog else None
            debe_ejecutar = (
                freq == "DIARIO"
                or (freq == "FECHA_UNICA" and f_prog == ahora.date())
                or (freq == "SEMANAL" and f_prog and f_prog.weekday() == ahora.weekday())
                or (freq == "MENSUAL" and dia_mensual_objetivo is not None and dia_mensual_objetivo == ahora.day)
            )
            if not debe_ejecutar:
                return

            os.makedirs(BACKUP_DIR, exist_ok=True)
            nombre_archivo = f"respaldo_auto_{ahora.strftime('%Y%m%d_%H%M%S')}.sql"
            ruta_final = os.path.join(BACKUP_DIR, nombre_archivo)
            ruta_tmp = f"{ruta_final}.tmp"
            try:
                with open(ruta_tmp, "w", encoding="utf-8") as f:
                    for chunk in generar_sql_respaldo_chunks():
                        f.write(chunk)
                os.replace(ruta_tmp, ruta_final)
            except Exception:
                if os.path.exists(ruta_tmp):
                    try:
                        os.remove(ruta_tmp)
                    except OSError:
                        pass
                raise

            nuevo_activo = 0 if freq == "FECHA_UNICA" else 1
            cursor.execute(
                "UPDATE config_respaldos SET ultimo_respaldo = NOW(), activo = %s WHERE id = 1",
                (nuevo_activo,),
            )
            cursor.execute(
                "INSERT INTO auditoria_logs (usuario, rol, accion, detalle, ip_origen, equipo) VALUES (%s, %s, %s, %s, %s, %s)",
                ("Sistema Automático", "SUPERADMIN", "RESPALDO_AUTO", f"Generó respaldo programado: {nombre_archivo}", "localhost", "Servidor"),
            )
        conn.commit()
        logger.info("Respaldo automático generado: %s", nombre_archivo)


async def tarea_respaldos_programados() -> None:
    while True:
        await asyncio.sleep(20)
        try:
            await asyncio.to_thread(_ejecutar_respaldo_programado_sync)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error ejecutando respaldo automático programado")


@asynccontextmanager
async def lifespan(app: FastAPI):
    inicializar_usuarios_por_defecto()
    tarea = asyncio.create_task(tarea_respaldos_programados())
    try:
        yield
    finally:
        tarea.cancel()
        try:
            await tarea
        except asyncio.CancelledError:
            pass
        _db_pool.cerrar_todas()


_habilitar_docs = os.getenv("ENABLE_DOCS", "false").lower() == "true"
app = FastAPI(
    title="Sistema Veterinario",
    lifespan=lifespan,
    docs_url="/docs" if _habilitar_docs else None,
    redoc_url="/redoc" if _habilitar_docs else None,
    openapi_url="/openapi.json" if _habilitar_docs else None,
)

_https_only = os.getenv("HTTPS_ONLY", "false").lower() == "true"
app.add_middleware(
    SessionMiddleware,
    secret_key=_obtener_secret_key(),
    session_cookie="vet_session",
    same_site="lax",
    https_only=_https_only,
    max_age=60 * 60 * 12,
)
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def render_template(request: Request, template_name: str, context: dict, status_code: int = 200) -> HTMLResponse:
    ctx = {
        "request": request,
        "csrf_token": obtener_csrf_token(request),
        "asset_v": ASSET_VERSION,
        **context,
    }
    return templates.TemplateResponse(request=request, name=template_name, context=ctx, status_code=status_code)


@app.middleware("http")
async def agregar_cabeceras_seguridad(request: Request, call_next):
    equipo_cookie = request.cookies.get("vet_equipo", "")
    es_nuevo = False
    if EQUIPO_RE.match(equipo_cookie):
        equipo_id = equipo_cookie
    else:
        equipo_id = f"PC-{secrets.token_hex(2).upper()}"
        es_nuevo = True
    request.state.equipo_id = equipo_id

    response = await call_next(request)
    if es_nuevo and not request.url.path.startswith("/static/"):
        response.set_cookie(
            key="vet_equipo",
            value=equipo_id,
            max_age=60 * 60 * 24 * 365 * 5,
            httponly=True,
            samesite="lax",
            secure=_https_only,
        )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "object-src 'none'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    return response


def usuario_actual(request: Request) -> Optional[dict]:
    sesion_user = request.session.get("user")
    if not sesion_user or not isinstance(sesion_user, dict) or not sesion_user.get("id"):
        return None

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT id, username, nombre_completo, rol, activo, debe_cambiar_password FROM usuarios WHERE id = %s LIMIT 1",
                (sesion_user["id"],),
            )
            db_user = cursor.fetchone()

    if not db_user or not db_user.get("activo"):
        request.session.pop("user", None)
        return None

    actualizado = {
        "id": db_user["id"],
        "username": db_user["username"],
        "nombre_completo": db_user["nombre_completo"],
        "rol": db_user["rol"],
        "debe_cambiar_password": bool(db_user.get("debe_cambiar_password", 0)),
    }
    if actualizado != sesion_user:
        request.session["user"] = actualizado
    return actualizado


def exigir_sesion_get(request: Request, roles_permitidos: Optional[tuple[str, ...]] = None) -> tuple[Optional[dict], Optional[RedirectResponse]]:
    user = usuario_actual(request)
    if not user:
        return None, RedirectResponse(url="/login", status_code=303)
    if user.get("debe_cambiar_password"):
        return None, RedirectResponse(url="/cambiar-password", status_code=303)
    if roles_permitidos and user["rol"] not in roles_permitidos:
        raise HTTPException(status_code=403, detail="Acceso denegado para tu perfil.")
    return user, None


def exigir_sesion_accion(request: Request, roles_permitidos: tuple[str, ...]) -> dict:
    user = usuario_actual(request)
    if not user:
        raise HTTPException(status_code=401, detail="Sesión expirada. Inicia sesión nuevamente.")
    if user.get("debe_cambiar_password"):
        raise HTTPException(status_code=403, detail="Debes cambiar tu contraseña antes de realizar esta acción.")
    if user["rol"] not in roles_permitidos:
        raise HTTPException(status_code=403, detail="Acceso denegado para tu perfil.")
    return user


@app.get("/login", response_class=HTMLResponse)
def vista_login(request: Request):
    user = usuario_actual(request)
    if user:
        if user.get("debe_cambiar_password"):
            return RedirectResponse(url="/cambiar-password", status_code=303)
        destino = "/admin/usuarios" if user["rol"] == "SUPERADMIN" else "/"
        return RedirectResponse(url=destino, status_code=303)
    _, error = pop_flash(request)
    return render_template(request, "login.html", {"error": error})


@app.post("/login")
def procesar_login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    ip = obtener_ip(request)
    usuario_limpio = username.strip()

    if login_esta_bloqueado(ip, usuario_limpio):
        return render_template(
            request,
            "login.html",
            {"error": "Demasiados intentos fallidos. Espera 5 minutos antes de volver a intentar."},
            status_code=429,
        )

    user_dict = None
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM usuarios WHERE username = %s AND activo = 1", (usuario_limpio,))
            user = cursor.fetchone()
            if user and verificar_password(password, user["password_hash"]):
                user_dict = {
                    "id": user["id"],
                    "username": user["username"],
                    "nombre_completo": user["nombre_completo"],
                    "rol": user["rol"],
                    "debe_cambiar_password": bool(user.get("debe_cambiar_password", 0)),
                }
                registrar_auditoria(cursor, request, user_dict, "LOGIN", "Inicio de sesión exitoso.")
            else:
                registrar_auditoria_anonima(
                    cursor,
                    request,
                    usuario_limpio or "desconocido",
                    "ANONIMO",
                    "LOGIN_FALLIDO",
                    f"Intento fallido de inicio de sesión para '{usuario_limpio}'.",
                )
        conn.commit()

    if not user_dict:
        registrar_intento_fallido(ip, usuario_limpio)
        return render_template(
            request,
            "login.html",
            {"error": "Usuario o contraseña incorrectos."},
            status_code=401,
        )

    limpiar_intentos_usuario(ip, usuario_limpio)
    # Rotar token CSRF al autenticar para evitar fijación
    request.session.clear()
    request.session["user"] = user_dict
    request.session["csrf_token"] = secrets.token_urlsafe(32)

    if user_dict["debe_cambiar_password"]:
        return RedirectResponse(url="/cambiar-password", status_code=303)
    if user_dict["rol"] == "SUPERADMIN":
        return RedirectResponse(url="/admin/usuarios", status_code=303)
    return RedirectResponse(url="/", status_code=303)


@app.post("/logout")
def cerrar_sesion(request: Request, _csrf: None = Depends(verificar_csrf)):
    user = usuario_actual(request)
    if user:
        try:
            with obtener_conexion() as conn:
                with conn.cursor() as cursor:
                    registrar_auditoria(cursor, request, user, "LOGOUT", "Cierre de sesión.")
                conn.commit()
        except Exception:
            logger.exception("No se pudo auditar el cierre de sesión")
    request.session.clear()
    return RedirectResponse(url="/login", status_code=303)


@app.get("/", response_class=HTMLResponse)
def inicio(request: Request, q: str = "", tipo: str = "", estado: str = ""):
    user, redir = exigir_sesion_get(request)
    if redir:
        return redir
    if user["rol"] == "SUPERADMIN":
        return RedirectResponse(url="/admin/usuarios", status_code=303)

    msg, error = pop_flash(request)
    termino = q.strip()
    tipos_filtro_validos = ("SOCIO_TODOS",) + TIPOS_PLAN_VALIDOS
    estados_filtro_validos = ("AL_DIA", "TOLERANCIA", "MOROSO", "BAJA", "CARENCIA", "PARTICULAR")
    tipo_filtro = tipo if (user["rol"] == "ADMIN" and tipo in tipos_filtro_validos) else ""
    estado_filtro = estado if (user["rol"] == "ADMIN" and estado in estados_filtro_validos) else ""

    condiciones, parametros = [], []
    if termino:
        like = f"%{termino}%"
        condiciones.append("(p.nombre LIKE %s OR pr.nombre_completo LIKE %s OR pr.cedula LIKE %s OR pr.telefono LIKE %s)")
        parametros.extend([like, like, like, like])
    if tipo_filtro == "SOCIO_TODOS":
        condiciones.append("pr.tipo_cliente IN ('SOCIO', 'SOCIO_ANUAL_MENSUAL', 'SOCIO_ANUAL_CONTADO')")
    elif tipo_filtro:
        condiciones.append("pr.tipo_cliente = %s")
        parametros.append(tipo_filtro)
    where_sql = f"WHERE {' AND '.join(condiciones)}" if condiciones else ""

    hoy_fecha = date.today()
    resumen_admin = None
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            if user["rol"] == "ADMIN":
                limite_sql = 500 if estado_filtro else 50
                cursor.execute(
                    f"""SELECT p.id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                               pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                        FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                        {where_sql} ORDER BY p.id DESC LIMIT {limite_sql}""",
                    tuple(parametros),
                )
                pacientes_raw = cursor.fetchall()
                pacientes = []
                for p in pacientes_raw:
                    plan = calcular_estado_plan(
                        p["tipo_cliente"],
                        p["fecha_ultimo_pago"],
                        hoy=hoy_fecha,
                        fecha_alta_socio=p.get("fecha_alta_socio"),
                        sin_carencia=bool(p.get("sin_carencia")),
                    )
                    if estado_filtro == "CARENCIA":
                        if not plan["en_carencia"]:
                            continue
                    elif estado_filtro and plan["estado"] != estado_filtro:
                        continue
                    p["plan"] = plan
                    p["tarifa"] = plan["tarifa"]
                    p["saldo_pendiente"] = plan["saldo_pendiente"]
                    p["dias_restantes"] = plan["dias_restantes"]
                    pacientes.append(p)
                    if len(pacientes) >= 50:
                        break

                # Agregación por propietario (evita doble conteo si un dueño tiene varias mascotas)
                cursor.execute(
                    """SELECT pr.id,
                              MIN(p.id) AS paciente_id,
                              GROUP_CONCAT(p.nombre ORDER BY p.id ASC SEPARATOR ', ') AS mascota,
                              pr.nombre_completo AS dueno,
                              pr.telefono,
                              pr.tipo_cliente,
                              pr.fecha_ultimo_pago,
                              pr.fecha_alta_socio,
                              pr.sin_carencia
                       FROM propietarios pr
                       INNER JOIN pacientes p ON p.propietario_id = pr.id
                       GROUP BY pr.id, pr.nombre_completo, pr.telefono, pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia"""
                )
                socios_vigentes = 0
                socios_vencidos = 0
                particulares_30d = 0
                cant_tolerancia = 0
                cant_morosos = 0
                cant_bajas = 0
                para_avisar = []

                for prop in cursor.fetchall():
                    plan = calcular_estado_plan(
                        prop["tipo_cliente"],
                        prop["fecha_ultimo_pago"],
                        hoy=hoy_fecha,
                        fecha_alta_socio=prop.get("fecha_alta_socio"),
                        sin_carencia=bool(prop.get("sin_carencia")),
                    )
                    if plan["es_socio"]:
                        if plan["estado"] in ("AL_DIA", "TOLERANCIA"):
                            socios_vigentes += plan["tarifa"]
                            if plan["estado"] == "TOLERANCIA":
                                cant_tolerancia += 1
                        else:
                            socios_vencidos += plan["saldo_pendiente"]
                            if plan["estado"] == "BAJA":
                                cant_bajas += 1
                            else:
                                cant_morosos += 1
                    elif plan["es_reciente_30d"]:
                        particulares_30d += plan["tarifa"]

                    if plan["necesita_aviso"]:
                        monto_aviso = plan["monto_reactivar"] if plan["estado"] == "BAJA" else plan["tarifa"]
                        para_avisar.append(
                            {
                                "id": prop["paciente_id"],
                                "mascota": prop["mascota"],
                                "dueno": prop["dueno"],
                                "telefono": prop["telefono"],
                                "tipo_cliente": plan["tipo_cliente"],
                                "plan_nombre": plan["plan_nombre"],
                                "estado": plan["estado"],
                                "dias_restantes": plan["dias_restantes"],
                                "fin_tolerancia": plan["fin_tolerancia"].strftime("%d/%m/%Y") if plan["fin_tolerancia"] else "",
                                "dias_para_baja": plan["dias_para_baja"],
                                "cuotas_adeudadas": plan["cuotas_adeudadas"],
                                "monto": monto_aviso,
                                "orden_aviso": plan["orden_aviso"],
                                "fecha_ultimo_pago": plan["fecha_ultimo_pago"],
                            }
                        )

                para_avisar.sort(key=lambda item: (item["orden_aviso"], item["fecha_ultimo_pago"]))
                para_avisar = para_avisar[:50]

                resumen_admin = {
                    "socios_vigentes": socios_vigentes,
                    "socios_vencidos": socios_vencidos,
                    "particulares_30d": particulares_30d,
                    "total_vigente": socios_vigentes + particulares_30d,
                    "total_pendiente": socios_vencidos,
                    "cant_tolerancia": cant_tolerancia,
                    "cant_morosos": cant_morosos,
                    "cant_bajas": cant_bajas,
                    "para_avisar": para_avisar,
                }
            else:
                cursor.execute(
                    f"""SELECT p.id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                               pr.tipo_cliente, pr.fecha_ultimo_pago
                        FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                        {where_sql} ORDER BY p.id DESC LIMIT 50""",
                    tuple(parametros),
                )
                pacientes = []
                for p in cursor.fetchall():
                    plan_vet = calcular_estado_plan(p["tipo_cliente"], p["fecha_ultimo_pago"], hoy=hoy_fecha)
                    pacientes.append(
                        {
                            "id": p["id"],
                            "nombre": p["nombre"],
                            "especie": p["especie"],
                            "raza": p["raza"],
                            "dueno": p["dueno"],
                            "cedula": p["cedula"],
                            "telefono": p["telefono"],
                            "prioridad_urgencia": bool(plan_vet["prioridad_urgencia"]),
                        }
                    )

    return render_template(
        request,
        "index.html",
        {
            "user": user,
            "pacientes": pacientes,
            "resumen_admin": resumen_admin,
            "planes_catalogo": obtener_catalogo_planes(),
            "q": termino,
            "tipo": tipo_filtro,
            "estado": estado_filtro,
            "msg": msg,
            "error": error,
            "hoy": hoy_fecha.isoformat(),
        },
    )


@app.post("/paciente/nuevo")
def crear_paciente(
    request: Request,
    dueno_nombre: str = Form(..., min_length=2, max_length=120),
    dueno_cedula: str = Form(..., min_length=6, max_length=20),
    dueno_telefono: str = Form(..., min_length=4, max_length=30),
    tipo_cliente: str = Form("PAGO_UNICO"),
    fecha_ultimo_pago: date = Form(...),
    incluir_matricula: int = Form(0),
    nombre: str = Form(..., min_length=1, max_length=80),
    especie: str = Form(..., min_length=2, max_length=50),
    raza: str = Form("Mestizo", max_length=80),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    tipo_valido = tipo_cliente if tipo_cliente in TIPOS_PLAN_OFERTADOS else "PAGO_UNICO"
    cedula_limpia = dueno_cedula.strip()
    dueno_limpio = dueno_nombre.strip()
    tel_limpio = dueno_telefono.strip()
    nombre_limpio = nombre.strip()
    especie_limpia = especie.strip()
    raza_limpia = raza.strip() or "Mestizo"
    paga_matricula = bool(incluir_matricula == 1 and tipo_valido == "SOCIO")
    cobro = calcular_cobro_plan(None, tipo_valido, es_alta=True, incluir_matricula=paga_matricula)
    fecha_alta_socio = fecha_ultimo_pago if tipo_valido in TIPOS_SOCIO else None
    sin_carencia_flag = 1 if (tipo_valido == "SOCIO_ANUAL_CONTADO" or paga_matricula) else 0

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            # Reutilizar propietario si ya existe con la misma C.I. para evitar duplicados
            cursor.execute("SELECT id, fecha_alta_socio, sin_carencia FROM propietarios WHERE cedula = %s LIMIT 1", (cedula_limpia,))
            existente = cursor.fetchone()
            if existente:
                propietario_id = existente["id"]
                alta_final = existente["fecha_alta_socio"] or fecha_alta_socio
                sin_carencia_final = 1 if (existente.get("sin_carencia") or sin_carencia_flag) else 0
                cursor.execute(
                    """UPDATE propietarios
                       SET nombre_completo = %s, telefono = %s, tipo_cliente = %s, fecha_ultimo_pago = %s,
                           fecha_alta_socio = %s, sin_carencia = %s
                       WHERE id = %s""",
                    (dueno_limpio, tel_limpio, tipo_valido, fecha_ultimo_pago, alta_final, sin_carencia_final, propietario_id),
                )
            else:
                cursor.execute(
                    """INSERT INTO propietarios
                       (nombre_completo, cedula, telefono, tipo_cliente, fecha_ultimo_pago, fecha_alta_socio, sin_carencia)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (dueno_limpio, cedula_limpia, tel_limpio, tipo_valido, fecha_ultimo_pago, fecha_alta_socio, sin_carencia_flag),
                )
                propietario_id = cursor.lastrowid

            cursor.execute(
                "INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas) VALUES (%s, %s, %s, %s, '')",
                (propietario_id, nombre_limpio, especie_limpia, raza_limpia),
            )
            paciente_id = cursor.lastrowid

            detalle_pago = f"Alta de paciente '{nombre_limpio}' — {cobro['plan_nombre']}"
            if cobro["monto_matricula"] > 0:
                detalle_pago += f" + Matrícula/Consulta inmediata (${cobro['monto_matricula']}, sin carencia)"
            elif tipo_valido == "SOCIO":
                detalle_pago += f" (Carencia {DIAS_CARENCIA_SOCIO}d en consultas)"
            if cobro["descuento_pct"] > 0:
                detalle_pago += f" (Bonificación anual {cobro['descuento_pct']}%: -${cobro['descuento_monto']})"
            cursor.execute(
                """INSERT INTO pagos_planes
                   (propietario_id, paciente_id, tipo_movimiento, tipo_cliente, cuotas_deuda, monto_deuda,
                    monto_plan, descuento_pct, descuento_monto, monto_total, cobrado_por, detalle)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    propietario_id,
                    paciente_id,
                    cobro["tipo_movimiento"],
                    tipo_valido,
                    0,
                    0,
                    cobro["monto_plan"] + cobro["monto_matricula"],
                    cobro["descuento_pct"],
                    cobro["descuento_monto"],
                    cobro["monto_total"],
                    user["nombre_completo"],
                    detalle_pago[:255],
                ),
            )
            registrar_auditoria(
                cursor,
                request,
                user,
                "CREAR_PACIENTE",
                f"Alta paciente #{paciente_id} '{nombre_limpio}' ({especie_limpia}) - Propietario #{propietario_id}: {dueno_limpio} (C.I. {cedula_limpia}) - {detalle_pago} (${cobro['monto_total']})",
            )
        conn.commit()
    set_flash(
        request,
        "msg",
        f"Paciente '{nombre_limpio}' registrado ({cobro['plan_nombre']}) — Total cobrado: ${cobro['monto_total']:,}".replace(",", "."),
    )
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/paciente/{paciente_id}/editar")
def editar_paciente(
    request: Request,
    paciente_id: int,
    dueno_nombre: str = Form(..., min_length=2, max_length=120),
    dueno_cedula: str = Form(..., min_length=6, max_length=20),
    dueno_telefono: str = Form(..., min_length=4, max_length=30),
    nombre: str = Form(..., min_length=1, max_length=80),
    especie: str = Form(..., min_length=2, max_length=50),
    raza: str = Form("Mestizo", max_length=80),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT propietario_id FROM pacientes WHERE id = %s", (paciente_id,))
            fila = cursor.fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Paciente no encontrado.")
            propietario_id = fila["propietario_id"]

            cursor.execute(
                "UPDATE propietarios SET nombre_completo = %s, cedula = %s, telefono = %s WHERE id = %s",
                (dueno_nombre.strip(), dueno_cedula.strip(), dueno_telefono.strip(), propietario_id),
            )
            cursor.execute(
                "UPDATE pacientes SET nombre = %s, especie = %s, raza = %s WHERE id = %s",
                (nombre.strip(), especie.strip(), raza.strip() or "Mestizo", paciente_id),
            )
            registrar_auditoria(
                cursor,
                request,
                user,
                "EDITAR_PACIENTE",
                f"Editó datos de paciente #{paciente_id} ('{nombre.strip()}', {especie.strip()}) / Propietario #{propietario_id}: {dueno_nombre.strip()} (C.I. {dueno_cedula.strip()}, Tel: {dueno_telefono.strip()})",
            )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.get("/paciente/{paciente_id}", response_class=HTMLResponse)
def ver_paciente(request: Request, paciente_id: int, ver_todo: int = 0):
    user, redir = exigir_sesion_get(request, roles_permitidos=("ADMIN", "VET"))
    if redir:
        return redir

    msg, error = pop_flash(request)
    plan_info = None
    cobro_opciones = {}
    pagos_planes = []
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            if user["rol"] == "ADMIN":
                cursor.execute(
                    """SELECT p.id, p.propietario_id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                              pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                       FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id WHERE p.id = %s""",
                    (paciente_id,),
                )
                paciente = cursor.fetchone()
                if not paciente:
                    raise HTTPException(status_code=404, detail="Paciente no encontrado")
                plan_info = calcular_estado_plan(
                    paciente["tipo_cliente"],
                    paciente["fecha_ultimo_pago"],
                    fecha_alta_socio=paciente.get("fecha_alta_socio"),
                    sin_carencia=bool(paciente.get("sin_carencia")),
                )
                paciente["dias_restantes"] = plan_info["dias_restantes"]
                for codigo in TIPOS_PLAN_OFERTADOS:
                    cobro_opciones[codigo] = calcular_cobro_plan(plan_info, codigo)

                historias = []
                cursor.execute(
                    """SELECT * FROM suministros_medicamentos
                       WHERE paciente_id = %s
                       ORDER BY (estado = 'PENDIENTE') DESC, COALESCE(fecha_cobro, fecha_suministro) DESC, id DESC
                       LIMIT 100""",
                    (paciente_id,),
                )
                suministros = cursor.fetchall()
                for s in suministros:
                    pct_item, etiq_item = obtener_descuento_por_rubro(plan_info, s["tipo"])
                    s["desc_pct_aplicable"] = pct_item
                    s["desc_etiqueta"] = etiq_item
                cursor.execute(
                    """SELECT * FROM pagos_planes
                       WHERE propietario_id = %s
                       ORDER BY fecha_pago DESC, id DESC
                       LIMIT 30""",
                    (paciente["propietario_id"],),
                )
                pagos_planes = cursor.fetchall()
            else:
                cursor.execute(
                    """SELECT p.id, p.propietario_id, p.nombre, p.especie, p.raza, p.alergias_notas,
                              pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                              pr.tipo_cliente, pr.fecha_ultimo_pago
                       FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id WHERE p.id = %s""",
                    (paciente_id,),
                )
                fila_vet = cursor.fetchone()
                if not fila_vet:
                    raise HTTPException(status_code=404, detail="Paciente no encontrado")
                plan_vet = calcular_estado_plan(fila_vet["tipo_cliente"], fila_vet["fecha_ultimo_pago"])
                paciente = {
                    "id": fila_vet["id"],
                    "propietario_id": fila_vet["propietario_id"],
                    "nombre": fila_vet["nombre"],
                    "especie": fila_vet["especie"],
                    "raza": fila_vet["raza"],
                    "alergias_notas": fila_vet["alergias_notas"],
                    "dueno": fila_vet["dueno"],
                    "cedula": fila_vet["cedula"],
                    "telefono": fila_vet["telefono"],
                    "prioridad_urgencia": bool(plan_vet["prioridad_urgencia"]),
                }
                if ver_todo == 1:
                    cursor.execute("SELECT * FROM historias_clinicas WHERE paciente_id = %s ORDER BY fecha_consulta DESC, id DESC", (paciente_id,))
                else:
                    cursor.execute(
                        "SELECT * FROM historias_clinicas WHERE paciente_id = %s AND fecha_consulta >= DATE_SUB(CURDATE(), INTERVAL 5 YEAR) ORDER BY fecha_consulta DESC, id DESC",
                        (paciente_id,),
                    )
                historias = cursor.fetchall()
                cursor.execute(
                    """SELECT id, paciente_id, tipo, medicamento, cantidad, veterinario_nombre, fecha_suministro, estado
                       FROM suministros_medicamentos
                       WHERE paciente_id = %s AND origen = 'CONSULTORIO'
                       ORDER BY (estado = 'PENDIENTE') DESC, fecha_suministro DESC
                       LIMIT 10""",
                    (paciente_id,),
                )
                suministros = cursor.fetchall()

    return render_template(
        request,
        "paciente.html",
        {
            "user": user,
            "paciente": paciente,
            "plan_info": plan_info,
            "cobro_opciones": cobro_opciones,
            "planes_catalogo": obtener_catalogo_planes(),
            "pagos_planes": pagos_planes,
            "historias": historias,
            "suministros": suministros,
            "ver_todo": ver_todo,
            "msg": msg,
            "error": error,
            "hoy": date.today().isoformat(),
        },
    )


@app.post("/propietario/{propietario_id}/renovar")
def renovar_pago(
    request: Request,
    propietario_id: int,
    paciente_id: int = Form(...),
    tipo_cliente: str = Form("PAGO_UNICO"),
    incluir_matricula: int = Form(0),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    tipo_valido = tipo_cliente if tipo_cliente in TIPOS_PLAN_OFERTADOS else "PAGO_UNICO"
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT p.id, pr.tipo_cliente AS tipo_actual, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                   FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                   WHERE p.id = %s AND p.propietario_id = %s LIMIT 1""",
                (paciente_id, propietario_id),
            )
            fila = cursor.fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Relación paciente/propietario no encontrada.")

            plan_actual = calcular_estado_plan(
                fila["tipo_actual"],
                fila["fecha_ultimo_pago"],
                fecha_alta_socio=fila.get("fecha_alta_socio"),
                sin_carencia=bool(fila.get("sin_carencia")),
            )
            paga_matricula = bool(incluir_matricula == 1 and tipo_valido == "SOCIO")
            cobro = calcular_cobro_plan(plan_actual, tipo_valido, incluir_matricula=paga_matricula)

            hoy_actual = date.today()
            if tipo_valido == "PAGO_UNICO":
                nueva_fecha_alta = None
                nuevo_sin_carencia = 0
            elif tipo_valido == "SOCIO_ANUAL_CONTADO":
                nueva_fecha_alta = fila.get("fecha_alta_socio") or hoy_actual
                nuevo_sin_carencia = 1
            else:
                # Socio Mensual: si ya era socio conserva su antigüedad; si venía de Particular arranca carencia salvo matrícula
                if plan_actual["es_socio"]:
                    nueva_fecha_alta = fila.get("fecha_alta_socio") or fila["fecha_ultimo_pago"]
                    nuevo_sin_carencia = 1 if (fila.get("sin_carencia") or cobro["monto_matricula"] > 0) else 0
                else:
                    nueva_fecha_alta = hoy_actual
                    nuevo_sin_carencia = 1 if cobro["monto_matricula"] > 0 else 0

            cursor.execute(
                """UPDATE propietarios
                   SET fecha_ultimo_pago = CURDATE(), tipo_cliente = %s, fecha_alta_socio = %s, sin_carencia = %s
                   WHERE id = %s""",
                (tipo_valido, nueva_fecha_alta, nuevo_sin_carencia, propietario_id),
            )

            if cobro["tipo_movimiento"] == "REACTIVACION":
                detalle = (
                    f"Reactivó socio ({cobro['plan_nombre']}): deuda {cobro['cuotas_deuda']} cuota(s) "
                    f"(${cobro['monto_deuda']}) + mes/plan actual (${cobro['monto_plan']}) = Total ${cobro['monto_total']}"
                )
                accion_audit = "REACTIVAR_SOCIO"
                msg_flash = (
                    f"Socio reactivado con todos los derechos (10% OFF activo nuevamente). "
                    f"Cobro registrado: deuda ${cobro['monto_deuda']} + plan ${cobro['monto_plan']} = Total ${cobro['monto_total']}."
                )
            else:
                detalle = f"Registró {cobro['plan_nombre']} — Total ${cobro['monto_total']}"
                if cobro["monto_matricula"] > 0:
                    detalle += f" (incl. matrícula/consulta ${cobro['monto_matricula']}, sin carencia)"
                if cobro["descuento_pct"] > 0:
                    detalle += f" (Bonificación anual {cobro['descuento_pct']}%: -${cobro['descuento_monto']})"
                accion_audit = "RENOVAR_PLAN"
                msg_flash = f"Pago registrado ({cobro['plan_nombre']}): Total ${cobro['monto_total']}."
                if cobro["monto_matricula"] > 0:
                    msg_flash += f" Incluye matrícula (${cobro['monto_matricula']}): queda sin carencia."
                if cobro["descuento_pct"] > 0:
                    msg_flash += f" Bonificación anual aplicada: -{cobro['descuento_pct']}% (-${cobro['descuento_monto']})."

            cursor.execute(
                """INSERT INTO pagos_planes
                   (propietario_id, paciente_id, tipo_movimiento, tipo_cliente, cuotas_deuda, monto_deuda,
                    monto_plan, descuento_pct, descuento_monto, monto_total, cobrado_por, detalle)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    propietario_id,
                    paciente_id,
                    cobro["tipo_movimiento"],
                    tipo_valido,
                    cobro["cuotas_deuda"],
                    cobro["monto_deuda"],
                    cobro["monto_plan"] + cobro["monto_matricula"],
                    cobro["descuento_pct"],
                    cobro["descuento_monto"],
                    cobro["monto_total"],
                    user["nombre_completo"],
                    detalle[:255],
                ),
            )
            registrar_auditoria(
                cursor,
                request,
                user,
                accion_audit,
                f"Propietario #{propietario_id} (paciente #{paciente_id}): {detalle}",
            )
        conn.commit()
    set_flash(request, "msg", msg_flash)
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/paciente/{paciente_id}/alerta")
def actualizar_alerta(
    request: Request,
    paciente_id: int,
    alergias_notas: str = Form("", max_length=255),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id FROM pacientes WHERE id = %s LIMIT 1", (paciente_id,))
            if not cursor.fetchone():
                raise HTTPException(status_code=404, detail="Paciente no encontrado.")
            cursor.execute("UPDATE pacientes SET alergias_notas = %s WHERE id = %s", (alergias_notas.strip(), paciente_id))
            registrar_auditoria(
                cursor,
                request,
                user,
                "EDITAR_ALERTA",
                f"Actualizó alerta médica del paciente #{paciente_id}: '{alergias_notas.strip()}'",
            )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/paciente/{paciente_id}/historia")
def agregar_historia(
    request: Request,
    paciente_id: int,
    fecha_consulta: date = Form(...),
    motivo: str = Form(..., min_length=2, max_length=200),
    diagnostico: str = Form(..., min_length=2),
    tratamiento: str = Form(..., min_length=2),
    peso_kg: Optional[str] = Form(None),
    alimento_racion: Optional[str] = Form(None),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    try:
        peso_valor = parsear_peso_kg(peso_kg)
    except HTTPException as exc:
        set_flash(request, "error", str(exc.detail))
        return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

    alimento_valor = alimento_racion.strip()[:255] if alimento_racion and alimento_racion.strip() else None
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id FROM pacientes WHERE id = %s LIMIT 1", (paciente_id,))
            if not cursor.fetchone():
                raise HTTPException(status_code=404, detail="Paciente no encontrado.")
            cursor.execute(
                "INSERT INTO historias_clinicas (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg, alimento_racion, veterinario_nombre) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (paciente_id, fecha_consulta, motivo.strip(), diagnostico.strip(), tratamiento.strip(), peso_valor, alimento_valor, user["nombre_completo"]),
            )
            historia_id = cursor.lastrowid
            registrar_auditoria(
                cursor,
                request,
                user,
                "CREAR_HISTORIA",
                f"Agregó evolución #{historia_id} al paciente #{paciente_id} (Motivo: {motivo.strip()})",
            )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/historia/{historia_id}/editar")
def editar_historia(
    request: Request,
    historia_id: int,
    paciente_id: int = Form(...),
    fecha_consulta: date = Form(...),
    motivo: str = Form(..., min_length=2, max_length=200),
    diagnostico: str = Form(..., min_length=2),
    tratamiento: str = Form(..., min_length=2),
    peso_kg: Optional[str] = Form(None),
    alimento_racion: Optional[str] = Form(None),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    try:
        peso_valor = parsear_peso_kg(peso_kg)
    except HTTPException as exc:
        set_flash(request, "error", str(exc.detail))
        return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

    alimento_valor = alimento_racion.strip()[:255] if alimento_racion and alimento_racion.strip() else None
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """UPDATE historias_clinicas
                   SET fecha_consulta = %s, motivo = %s, diagnostico = %s, tratamiento = %s, peso_kg = %s, alimento_racion = %s
                   WHERE id = %s AND paciente_id = %s""",
                (fecha_consulta, motivo.strip(), diagnostico.strip(), tratamiento.strip(), peso_valor, alimento_valor, historia_id, paciente_id),
            )
            if cursor.rowcount > 0:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "EDITAR_HISTORIA",
                    f"Editó evolución #{historia_id} del paciente #{paciente_id} (Motivo: {motivo.strip()})",
                )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/paciente/{paciente_id}/medicamento")
def suministrar_medicamento(
    request: Request,
    paciente_id: int,
    tipo: List[str] = Form(...),
    medicamento: List[str] = Form(...),
    cantidad: List[str] = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id FROM pacientes WHERE id = %s LIMIT 1", (paciente_id,))
            if not cursor.fetchone():
                raise HTTPException(status_code=404, detail="Paciente no encontrado.")
            for t, med, cant in list(zip(tipo, medicamento, cantidad))[:5]:
                med_limpio = med.strip()[:150]
                cant_limpio = cant.strip()[:80]
                if not med_limpio or not cant_limpio:
                    continue
                tipo_valido = t if t in TIPOS_SUMINISTRO_VET else "Otro"
                cursor.execute(
                    """INSERT INTO suministros_medicamentos (paciente_id, tipo, medicamento, cantidad, veterinario_nombre)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (paciente_id, tipo_valido, med_limpio, cant_limpio, user["nombre_completo"]),
                )
                suministro_id = cursor.lastrowid
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "SUMINISTRAR_MED",
                    f"Suministro #{suministro_id} al paciente #{paciente_id}: [{tipo_valido}] {med_limpio} ({cant_limpio})",
                )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/editar")
def editar_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    tipo: str = Form(...),
    medicamento: str = Form(..., min_length=2, max_length=150),
    cantidad: str = Form(..., min_length=1, max_length=80),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    tipo_valido = tipo if tipo in TIPOS_SUMINISTRO_VET else "Otro"
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """UPDATE suministros_medicamentos
                   SET tipo = %s, medicamento = %s, cantidad = %s
                   WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'""",
                (tipo_valido, medicamento.strip(), cantidad.strip(), suministro_id, paciente_id),
            )
            if cursor.rowcount > 0:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "EDITAR_MED",
                    f"Editó suministro pendiente #{suministro_id} del paciente #{paciente_id}: [{tipo_valido}] {medicamento.strip()} ({cantidad.strip()})",
                )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/eliminar")
def eliminar_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT tipo, medicamento, cantidad FROM suministros_medicamentos WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'",
                (suministro_id, paciente_id),
            )
            item = cursor.fetchone()
            if item:
                cursor.execute(
                    "DELETE FROM suministros_medicamentos WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'",
                    (suministro_id, paciente_id),
                )
                if cursor.rowcount > 0:
                    registrar_auditoria(
                        cursor,
                        request,
                        user,
                        "ELIMINAR_MED",
                        f"Eliminó suministro pendiente #{suministro_id} del paciente #{paciente_id}: [{item['tipo']}] {item['medicamento']} ({item['cantidad']})",
                    )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/cobrar")
def cobrar_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    precio_lista: float = Form(..., ge=0, le=99999999.99),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    if not math.isfinite(precio_lista):
        raise HTTPException(status_code=400, detail="Monto inválido.")

    msg_flash = ""
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT s.tipo, pr.tipo_cliente, pr.fecha_ultimo_pago
                   FROM suministros_medicamentos s
                   INNER JOIN pacientes p ON s.paciente_id = p.id
                   INNER JOIN propietarios pr ON p.propietario_id = pr.id
                   WHERE s.id = %s AND s.paciente_id = %s AND s.estado = 'PENDIENTE' LIMIT 1""",
                (suministro_id, paciente_id),
            )
            fila = cursor.fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Suministro pendiente no encontrado.")

            plan = calcular_estado_plan(fila["tipo_cliente"], fila["fecha_ultimo_pago"])
            pct_desc, etiq_desc = obtener_descuento_por_rubro(plan, fila["tipo"])
            calc = calcular_precio_con_descuento_socio(precio_lista, descuento_pct_override=pct_desc)

            cursor.execute(
                """UPDATE suministros_medicamentos
                   SET estado = 'COBRADO', precio_lista = %s, descuento_pct = %s, descuento_monto = %s,
                       monto = %s, fecha_cobro = NOW(), cobrado_por = %s
                   WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'""",
                (
                    calc["precio_lista"],
                    calc["descuento_pct"],
                    calc["descuento_monto"],
                    calc["monto_final"],
                    user["nombre_completo"],
                    suministro_id,
                    paciente_id,
                ),
            )
            if cursor.rowcount > 0:
                if calc["descuento_pct"] > 0:
                    detalle_cobro = (
                        f"Cobró ${calc['monto_final']:.2f} "
                        f"(Lista ${calc['precio_lista']:.2f} - {etiq_desc}: -${calc['descuento_monto']:.2f}) "
                        f"por [{fila['tipo']}] #{suministro_id} del paciente #{paciente_id}"
                    )
                    msg_flash = (
                        f"Cobro registrado [{fila['tipo']}]: ${calc['monto_final']:.2f} "
                        f"(Lista ${calc['precio_lista']:.2f} — {etiq_desc}: -${calc['descuento_monto']:.2f})."
                    )
                else:
                    detalle_cobro = f"Cobró ${calc['monto_final']:.2f} por [{fila['tipo']}] #{suministro_id} del paciente #{paciente_id}"
                    msg_flash = f"Cobro registrado [{fila['tipo']}]: ${calc['monto_final']:.2f}."
                registrar_auditoria(cursor, request, user, "COBRO_MED", detalle_cobro)
        conn.commit()
    if msg_flash:
        set_flash(request, "msg", msg_flash)
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/paciente/{paciente_id}/venta-mostrador")
def venta_mostrador(
    request: Request,
    paciente_id: int,
    categoria: str = Form(...),
    producto: str = Form(..., min_length=2, max_length=150),
    cantidad: str = Form("1 unidad", min_length=1, max_length=80),
    precio_lista: float = Form(..., ge=0.01, le=99999999.99),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    if categoria not in CATEGORIAS_MOSTRADOR:
        set_flash(request, "error", "Categoría de producto o servicio inválida.")
        return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)
    if not math.isfinite(precio_lista):
        raise HTTPException(status_code=400, detail="Precio de lista inválido.")

    producto_limpio = producto.strip()[:150]
    cantidad_limpia = cantidad.strip()[:80] or "1 unidad"

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT pr.tipo_cliente, pr.fecha_ultimo_pago
                   FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                   WHERE p.id = %s LIMIT 1""",
                (paciente_id,),
            )
            prop = cursor.fetchone()
            if not prop:
                raise HTTPException(status_code=404, detail="Paciente no encontrado.")

            plan = calcular_estado_plan(prop["tipo_cliente"], prop["fecha_ultimo_pago"])
            pct_desc, etiq_desc = obtener_descuento_por_rubro(plan, categoria)
            calc = calcular_precio_con_descuento_socio(precio_lista, descuento_pct_override=pct_desc)

            cursor.execute(
                """INSERT INTO suministros_medicamentos
                   (paciente_id, tipo, medicamento, cantidad, veterinario_nombre, estado, origen,
                    precio_lista, descuento_pct, descuento_monto, monto, fecha_cobro, cobrado_por)
                   VALUES (%s, %s, %s, %s, 'Mostrador', 'COBRADO', 'MOSTRADOR', %s, %s, %s, %s, NOW(), %s)""",
                (
                    paciente_id,
                    categoria,
                    producto_limpio,
                    cantidad_limpia,
                    calc["precio_lista"],
                    calc["descuento_pct"],
                    calc["descuento_monto"],
                    calc["monto_final"],
                    user["nombre_completo"],
                ),
            )
            venta_id = cursor.lastrowid

            if calc["descuento_pct"] > 0:
                detalle = (
                    f"Cobro mostrador #{venta_id} [{categoria}] '{producto_limpio}' ({cantidad_limpia}) "
                    f"paciente #{paciente_id}: ${calc['monto_final']:.2f} "
                    f"(Lista ${calc['precio_lista']:.2f} - {etiq_desc}: -${calc['descuento_monto']:.2f})"
                )
                msg_flash = (
                    f"Cobro registrado [{categoria}]: {producto_limpio} — Total cobrado: ${calc['monto_final']:.2f} "
                    f"(Lista ${calc['precio_lista']:.2f}, {etiq_desc}: -${calc['descuento_monto']:.2f})."
                )
            else:
                detalle = (
                    f"Cobro mostrador #{venta_id} [{categoria}] '{producto_limpio}' ({cantidad_limpia}) "
                    f"paciente #{paciente_id}: ${calc['monto_final']:.2f} ({etiq_desc})"
                )
                msg_flash = f"Cobro registrado [{categoria}]: {producto_limpio} — Total cobrado: ${calc['monto_final']:.2f}."

            registrar_auditoria(cursor, request, user, "VENTA_MOSTRADOR", detalle)
        conn.commit()
    set_flash(request, "msg", msg_flash)
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/editar-cobro")
def editar_cobro_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    precio_lista: float = Form(..., ge=0, le=99999999.99),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    if not math.isfinite(precio_lista):
        raise HTTPException(status_code=400, detail="Monto inválido.")

    msg_flash = ""
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT monto, precio_lista, descuento_pct FROM suministros_medicamentos WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'",
                (suministro_id, paciente_id),
            )
            previo = cursor.fetchone()
            if previo:
                pct_previo = int(previo.get("descuento_pct") or 0)
                calc = calcular_precio_con_descuento_socio(precio_lista, descuento_pct_override=pct_previo)
                cursor.execute(
                    """UPDATE suministros_medicamentos
                       SET precio_lista = %s, descuento_pct = %s, descuento_monto = %s,
                           monto = %s, fecha_cobro = NOW(), cobrado_por = %s
                       WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'""",
                    (
                        calc["precio_lista"],
                        calc["descuento_pct"],
                        calc["descuento_monto"],
                        calc["monto_final"],
                        user["nombre_completo"],
                        suministro_id,
                        paciente_id,
                    ),
                )
                if cursor.rowcount > 0:
                    anterior_txt = f"${previo['monto']:.2f}" if previo["monto"] is not None else "N/A"
                    extra_desc = (
                        f" (Lista ${calc['precio_lista']:.2f} - {calc['descuento_pct']}%: -${calc['descuento_monto']:.2f})"
                        if calc["descuento_pct"] > 0
                        else ""
                    )
                    registrar_auditoria(
                        cursor,
                        request,
                        user,
                        "EDITAR_COBRO",
                        f"Corrigió cobro #{suministro_id} (paciente #{paciente_id}) de {anterior_txt} a ${calc['monto_final']:.2f}{extra_desc}",
                    )
                    msg_flash = f"Cobro corregido a ${calc['monto_final']:.2f}{extra_desc}."
        conn.commit()
    if msg_flash:
        set_flash(request, "msg", msg_flash)
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/devolver")
def devolver_cobro_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT monto, medicamento FROM suministros_medicamentos WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'",
                (suministro_id, paciente_id),
            )
            item = cursor.fetchone()
            if item:
                cursor.execute(
                    """UPDATE suministros_medicamentos
                       SET estado = 'DEVUELTO', fecha_cobro = NOW(), cobrado_por = %s
                       WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'""",
                    (user["nombre_completo"], suministro_id, paciente_id),
                )
                if cursor.rowcount > 0:
                    registrar_auditoria(
                        cursor,
                        request,
                        user,
                        "DEVOLUCION_MED",
                        f"Registró devolución de ${item['monto']:.2f} por suministro #{suministro_id} ('{item['medicamento']}') del paciente #{paciente_id}",
                    )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.get("/cambiar-password", response_class=HTMLResponse)
def vista_cambiar_password(request: Request):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    _, error = pop_flash(request)
    return render_template(
        request,
        "cambiar_password.html",
        {
            "user": user,
            "error": error,
            "obligatorio": bool(user.get("debe_cambiar_password")),
        },
    )


@app.post("/cambiar-password")
def procesar_cambiar_password(
    request: Request,
    nueva_password: str = Form(..., min_length=6, max_length=128),
    confirmar_password: str = Form(..., min_length=6, max_length=128),
    password_actual: str = Form(""),
    _csrf: None = Depends(verificar_csrf),
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    obligatorio = bool(user.get("debe_cambiar_password"))
    if nueva_password != confirmar_password:
        return render_template(
            request,
            "cambiar_password.html",
            {"user": user, "error": "Las contraseñas no coinciden.", "obligatorio": obligatorio},
            status_code=400,
        )
    if nueva_password.strip() == "admin":
        return render_template(
            request,
            "cambiar_password.html",
            {"user": user, "error": "Elige una contraseña distinta a la predeterminada.", "obligatorio": obligatorio},
            status_code=400,
        )

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT password_hash FROM usuarios WHERE id = %s LIMIT 1", (user["id"],))
            fila = cursor.fetchone()
            if not fila:
                request.session.clear()
                return RedirectResponse(url="/login", status_code=303)

            if not obligatorio and not verificar_password(password_actual, fila["password_hash"]):
                return render_template(
                    request,
                    "cambiar_password.html",
                    {"user": user, "error": "La contraseña actual es incorrecta.", "obligatorio": obligatorio},
                    status_code=400,
                )

            if verificar_password(nueva_password, fila["password_hash"]):
                return render_template(
                    request,
                    "cambiar_password.html",
                    {"user": user, "error": "La nueva contraseña debe ser diferente a la actual.", "obligatorio": obligatorio},
                    status_code=400,
                )

            cursor.execute(
                "UPDATE usuarios SET password_hash = %s, debe_cambiar_password = 0 WHERE id = %s",
                (hash_password(nueva_password), user["id"]),
            )
            registrar_auditoria(cursor, request, user, "CAMBIAR_PASSWORD", "El usuario actualizó su contraseña.")
        conn.commit()

    user["debe_cambiar_password"] = False
    request.session["user"] = user
    set_flash(request, "msg", "Contraseña actualizada correctamente.")
    destino = "/admin/usuarios" if user["rol"] == "SUPERADMIN" else "/"
    return RedirectResponse(url=destino, status_code=303)


@app.get("/admin/usuarios", response_class=HTMLResponse)
def panel_admin_usuarios(request: Request):
    user, redir = exigir_sesion_get(request, roles_permitidos=("SUPERADMIN",))
    if redir:
        return redir

    msg, error = pop_flash(request)
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, username, nombre_completo, rol, activo FROM usuarios ORDER BY id ASC")
            usuarios = cursor.fetchall()

    return render_template(
        request,
        "admin_usuarios.html",
        {"user": user, "usuarios": usuarios, "msg": msg, "error": error},
    )


@app.get("/admin/auditoria", response_class=HTMLResponse)
def panel_auditoria(request: Request, accion: str = "", q: str = ""):
    user, redir = exigir_sesion_get(request, roles_permitidos=("SUPERADMIN",))
    if redir:
        return redir

    condiciones, params = [], []
    if accion.strip():
        condiciones.append("accion = %s")
        params.append(accion.strip())
    if q.strip():
        like = f"%{q.strip()}%"
        condiciones.append("(usuario LIKE %s OR detalle LIKE %s OR ip_origen LIKE %s OR equipo LIKE %s)")
        params.extend([like, like, like, like])
    where_sql = f"WHERE {' AND '.join(condiciones)}" if condiciones else ""

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                f"SELECT * FROM auditoria_logs {where_sql} ORDER BY id DESC LIMIT 250",
                tuple(params),
            )
            logs = cursor.fetchall()
            cursor.execute("SELECT DISTINCT accion FROM auditoria_logs ORDER BY accion ASC")
            acciones = [r["accion"] for r in cursor.fetchall()]

    return render_template(
        request,
        "admin_auditoria.html",
        {"user": user, "logs": logs, "acciones": acciones, "accion_sel": accion.strip(), "q": q.strip()},
    )


@app.post("/admin/usuarios/nuevo")
def crear_usuario_admin(
    request: Request,
    username: str = Form(..., min_length=3, max_length=50),
    nombre_completo: str = Form(..., min_length=2, max_length=120),
    password: str = Form(..., min_length=6, max_length=128),
    rol: str = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    username_limpio = username.strip()
    if not USERNAME_RE.match(username_limpio):
        set_flash(request, "error", "El nombre de usuario solo puede tener letras, números, punto, guion o guion bajo (3 a 50 caracteres).")
        return RedirectResponse(url="/admin/usuarios", status_code=303)
    if rol not in ("ADMIN", "VET"):
        set_flash(request, "error", "Rol inválido.")
        return RedirectResponse(url="/admin/usuarios", status_code=303)

    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO usuarios (username, password_hash, nombre_completo, rol, activo, debe_cambiar_password) VALUES (%s, %s, %s, %s, 1, 1)",
                    (username_limpio, hash_password(password), nombre_completo.strip(), rol),
                )
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "CREAR_USUARIO",
                    f"Creó usuario '{username_limpio}' ({nombre_completo.strip()}) con rol {rol}",
                )
            conn.commit()
    except pymysql.err.IntegrityError:
        set_flash(request, "error", "Ese nombre de usuario ya existe.")
        return RedirectResponse(url="/admin/usuarios", status_code=303)

    set_flash(request, "msg", f"Usuario '{username_limpio}' creado correctamente. Deberá cambiar su clave en el primer ingreso.")
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@app.post("/admin/usuarios/{usuario_id}/nombre")
def editar_nombre_usuario(
    request: Request,
    usuario_id: int,
    nombre_completo: str = Form(..., min_length=2, max_length=120),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    nuevo_nombre = nombre_completo.strip()
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT username, nombre_completo FROM usuarios WHERE id = %s", (usuario_id,))
            objetivo = cursor.fetchone()
            if not objetivo:
                set_flash(request, "error", "Usuario no encontrado.")
                return RedirectResponse(url="/admin/usuarios", status_code=303)

            cursor.execute("UPDATE usuarios SET nombre_completo = %s WHERE id = %s", (nuevo_nombre, usuario_id))
            registrar_auditoria(
                cursor,
                request,
                user,
                "EDITAR_NOMBRE",
                f"Cambió nombre de '{objetivo['username']}' de '{objetivo['nombre_completo']}' a '{nuevo_nombre}'",
            )
        conn.commit()

    if user["id"] == usuario_id:
        user["nombre_completo"] = nuevo_nombre
        request.session["user"] = user

    set_flash(request, "msg", "Nombre actualizado correctamente.")
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@app.post("/admin/usuarios/{usuario_id}/username")
def editar_username_usuario(
    request: Request,
    usuario_id: int,
    username: str = Form(..., min_length=3, max_length=50),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    nuevo_username = username.strip()
    if not USERNAME_RE.match(nuevo_username):
        set_flash(request, "error", "El usuario solo puede contener letras, números, punto, guion o guion bajo (sin espacios).")
        return RedirectResponse(url="/admin/usuarios", status_code=303)

    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT username FROM usuarios WHERE id = %s", (usuario_id,))
                objetivo = cursor.fetchone()
                if not objetivo:
                    set_flash(request, "error", "Usuario no encontrado.")
                    return RedirectResponse(url="/admin/usuarios", status_code=303)

                cursor.execute("UPDATE usuarios SET username = %s WHERE id = %s", (nuevo_username, usuario_id))
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "EDITAR_USERNAME",
                    f"Cambió nombre de usuario de '{objetivo['username']}' a '{nuevo_username}'",
                )
            conn.commit()
    except pymysql.err.IntegrityError:
        set_flash(request, "error", "Ese nombre de usuario ya existe.")
        return RedirectResponse(url="/admin/usuarios", status_code=303)

    if user["id"] == usuario_id:
        user["username"] = nuevo_username
        request.session["user"] = user

    set_flash(request, "msg", "Nombre de usuario actualizado.")
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@app.post("/admin/usuarios/{usuario_id}/rol")
def cambiar_rol_usuario(
    request: Request,
    usuario_id: int,
    rol: str = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))
    if rol not in ("ADMIN", "VET"):
        set_flash(request, "error", "Rol inválido.")
        return RedirectResponse(url="/admin/usuarios", status_code=303)

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE usuarios SET rol = %s WHERE id = %s AND rol != 'SUPERADMIN'",
                (rol, usuario_id),
            )
            if cursor.rowcount > 0:
                registrar_auditoria(cursor, request, user, "CAMBIAR_ROL", f"Cambió rol del usuario #{usuario_id} a {rol}")
        conn.commit()

    set_flash(request, "msg", "Rol actualizado.")
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@app.post("/admin/usuarios/{usuario_id}/estado")
def cambiar_estado_usuario(
    request: Request,
    usuario_id: int,
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT username, activo, rol FROM usuarios WHERE id = %s", (usuario_id,))
            objetivo = cursor.fetchone()
            if not objetivo or objetivo["rol"] == "SUPERADMIN" or usuario_id == user["id"]:
                set_flash(request, "error", "No se puede modificar el estado de este usuario.")
                return RedirectResponse(url="/admin/usuarios", status_code=303)

            nuevo_estado = 0 if objetivo["activo"] else 1
            cursor.execute("UPDATE usuarios SET activo = %s WHERE id = %s", (nuevo_estado, usuario_id))
            estado_txt = "ACTIVADO" if nuevo_estado else "DESACTIVADO"
            registrar_auditoria(
                cursor,
                request,
                user,
                "CAMBIAR_ESTADO_USUARIO",
                f"Marcó al usuario '{objetivo['username']}' como {estado_txt}",
            )
        conn.commit()

    set_flash(request, "msg", f"Usuario '{objetivo['username']}' {'activado' if nuevo_estado else 'desactivado'} correctamente.")
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@app.post("/admin/usuarios/{usuario_id}/reset-password")
def resetear_password_usuario(
    request: Request,
    usuario_id: int,
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    clave_temporal = f"vet-{secrets.token_urlsafe(8)}"
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT username FROM usuarios WHERE id = %s AND rol != 'SUPERADMIN'", (usuario_id,))
            objetivo = cursor.fetchone()
            if not objetivo:
                set_flash(request, "error", "No se puede resetear este usuario.")
                return RedirectResponse(url="/admin/usuarios", status_code=303)

            cursor.execute(
                "UPDATE usuarios SET password_hash = %s, debe_cambiar_password = 1 WHERE id = %s",
                (hash_password(clave_temporal), usuario_id),
            )
            registrar_auditoria(cursor, request, user, "RESET_PASSWORD", f"Reseteó contraseña de '{objetivo['username']}'")
        conn.commit()

    # Guardar en flash de sesión (nunca en query string / logs HTTP)
    set_flash(
        request,
        "msg",
        f"Clave de {objetivo['username']} reseteada. Nueva clave temporal: {clave_temporal} (deberá cambiarla al ingresar).",
    )
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@app.get("/admin/respaldos", response_class=HTMLResponse)
def vista_respaldos(request: Request):
    user, redir = exigir_sesion_get(request, roles_permitidos=("SUPERADMIN",))
    if redir:
        return redir

    msg, error = pop_flash(request)
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM config_respaldos WHERE id = 1")
            config = cursor.fetchone()

    archivos = []
    if os.path.isdir(BACKUP_DIR):
        for nombre in sorted(os.listdir(BACKUP_DIR), reverse=True):
            if nombre.endswith(".sql"):
                ruta = os.path.join(BACKUP_DIR, nombre)
                try:
                    stat = os.stat(ruta)
                    archivos.append(
                        {
                            "nombre": nombre,
                            "tamano": f"{stat.st_size / 1024:.1f} KB",
                            "fecha": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                        }
                    )
                except OSError:
                    continue

    return render_template(
        request,
        "admin_respaldos.html",
        {
            "user": user,
            "config": config,
            "archivos": archivos,
            "msg": msg,
            "error": error,
            "hoy": date.today().isoformat(),
        },
    )


@app.post("/admin/respaldos/descargar-ahora")
def descargar_respaldo_ahora(request: Request, _csrf: None = Depends(verificar_csrf)):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    nombre = f"respaldo_vetslan_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sql"
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            registrar_auditoria(cursor, request, user, "DESCARGAR_RESPALDO", f"Descargó respaldo manual: {nombre}")
        conn.commit()

    return StreamingResponse(
        generar_sql_respaldo_chunks(),
        media_type="application/sql",
        headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
    )


@app.post("/admin/respaldos/programar")
def programar_respaldo(
    request: Request,
    activo: int = Form(0),
    frecuencia: str = Form("DIARIO"),
    fecha_programada: Optional[str] = Form(None),
    hora_programada: str = Form("23:00"),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    freq_valida = frecuencia if frecuencia in ("FECHA_UNICA", "DIARIO", "SEMANAL", "MENSUAL") else "DIARIO"
    hora_limpia = hora_programada.strip()[:5]
    if not HORA_RE.match(hora_limpia):
        set_flash(request, "error", "Hora programada inválida (usa formato HH:MM).")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    fecha_val: Optional[date] = None
    if fecha_programada and fecha_programada.strip():
        try:
            fecha_val = date.fromisoformat(fecha_programada.strip())
        except ValueError:
            set_flash(request, "error", "Fecha programada inválida.")
            return RedirectResponse(url="/admin/respaldos", status_code=303)
    elif activo == 1 and freq_valida != "DIARIO":
        set_flash(request, "error", "Debes seleccionar una fecha de referencia para esta frecuencia.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE config_respaldos SET activo = %s, frecuencia = %s, fecha_programada = %s, hora_programada = %s WHERE id = 1",
                (1 if activo == 1 else 0, freq_valida, fecha_val, hora_limpia),
            )
            registrar_auditoria(
                cursor,
                request,
                user,
                "CONFIG_RESPALDO",
                f"Programación de respaldo: {'ACTIVO' if activo == 1 else 'INACTIVO'} | {freq_valida} | Fecha: {fecha_val or '-'} | Hora: {hora_limpia}",
            )
        conn.commit()
    set_flash(request, "msg", "Programación guardada correctamente.")
    return RedirectResponse(url="/admin/respaldos", status_code=303)


@app.get("/admin/respaldos/archivo/{nombre_archivo}")
def descargar_archivo_respaldo(request: Request, nombre_archivo: str):
    user, redir = exigir_sesion_get(request, roles_permitidos=("SUPERADMIN",))
    if redir:
        return redir

    if "/" in nombre_archivo or "\\" in nombre_archivo or ".." in nombre_archivo or not nombre_archivo.endswith(".sql"):
        raise HTTPException(status_code=400, detail="Nombre de archivo inválido.")

    ruta = os.path.realpath(os.path.join(BACKUP_DIR, nombre_archivo))
    base = os.path.realpath(BACKUP_DIR)
    if not ruta.startswith(base + os.sep) or not os.path.isfile(ruta):
        raise HTTPException(status_code=404, detail="Archivo no encontrado.")

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            registrar_auditoria(cursor, request, user, "DESCARGAR_RESPALDO_ARCHIVO", f"Descargó respaldo almacenado: {nombre_archivo}")
        conn.commit()

    return FileResponse(path=ruta, filename=nombre_archivo, media_type="application/sql")


def _verificar_password_superadmin(usuario_id: int, password_confirm: str) -> bool:
    if not password_confirm:
        return False
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT password_hash FROM usuarios WHERE id = %s AND rol = 'SUPERADMIN' AND activo = 1 LIMIT 1", (usuario_id,))
            fila = cursor.fetchone()
    return bool(fila and verificar_password(password_confirm, fila["password_hash"]))


def _finalizar_restauracion_respuesta(
    request: Request,
    user: dict,
    origen_txt: str,
    ejecutadas: int,
    respaldo_previo: str,
) -> RedirectResponse:
    # Registrar auditoría en la base ya restaurada y verificar si el usuario actual sigue existiendo
    sigue_activo = False
    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT id, activo FROM usuarios WHERE id = %s AND rol = 'SUPERADMIN' LIMIT 1", (user["id"],))
                fila = cursor.fetchone()
                sigue_activo = bool(fila and fila.get("activo"))
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "RESTAURAR_RESPALDO",
                    f"Restauró base de datos desde {origen_txt} ({ejecutadas} sentencias). Copia preventiva: {respaldo_previo}",
                )
            conn.commit()
    except Exception:
        logger.exception("No se pudo auditar la restauración de base de datos")

    if not sigue_activo:
        request.session.clear()
        set_flash(
            request,
            "error",
            "Base de datos restaurada correctamente. Inicia sesión nuevamente con un usuario válido del respaldo restaurado.",
        )
        return RedirectResponse(url="/login", status_code=303)

    set_flash(
        request,
        "msg",
        f"Base de datos restaurada correctamente desde {origen_txt} ({ejecutadas} sentencias ejecutadas). "
        f"Se guardó copia preventiva automática: {respaldo_previo}.",
    )
    return RedirectResponse(url="/admin/respaldos", status_code=303)


@app.post("/admin/respaldos/restaurar")
async def restaurar_respaldo_upload(
    request: Request,
    archivo_sql: UploadFile = File(...),
    password_confirm: str = Form(...),
    confirmar_reemplazo: str = Form(""),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    if confirmar_reemplazo != "1":
        set_flash(request, "error", "Debes marcar la casilla de confirmación antes de restaurar la base de datos.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    if not _verificar_password_superadmin(user["id"], password_confirm):
        set_flash(request, "error", "Contraseña de SUPERADMIN incorrecta. Restauración cancelada.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    nombre_archivo = (archivo_sql.filename or "").strip()
    if not nombre_archivo.lower().endswith(".sql"):
        set_flash(request, "error", "El archivo debe tener extensión .sql.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    raw_bytes = await archivo_sql.read(MAX_RESTORE_BYTES + 1)
    await archivo_sql.close()
    if not raw_bytes:
        set_flash(request, "error", "El archivo subido está vacío.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)
    if len(raw_bytes) > MAX_RESTORE_BYTES:
        set_flash(request, "error", "El archivo supera el límite máximo permitido de 50 MB.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    try:
        contenido_sql = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        set_flash(request, "error", "El archivo .sql no tiene codificación UTF-8 válida.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    try:
        ejecutadas, respaldo_previo = await asyncio.to_thread(restaurar_base_datos_sync, contenido_sql)
    except ValueError as exc:
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/respaldos", status_code=303)
    except Exception as exc:
        logger.exception("Error restaurando base de datos desde archivo subido")
        set_flash(
            request,
            "error",
            f"No se pudo completar la restauración ({exc}). Puedes recuperar la copia preventiva automática en la lista inferior.",
        )
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    nombre_seguro = os.path.basename(nombre_archivo)[:120]
    return _finalizar_restauracion_respuesta(request, user, f"archivo subido '{nombre_seguro}'", ejecutadas, respaldo_previo)


@app.post("/admin/respaldos/restaurar-servidor/{nombre_archivo}")
async def restaurar_respaldo_servidor(
    request: Request,
    nombre_archivo: str,
    password_confirm: str = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    if not _verificar_password_superadmin(user["id"], password_confirm):
        set_flash(request, "error", "Contraseña de SUPERADMIN incorrecta. Restauración cancelada.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    if "/" in nombre_archivo or "\\" in nombre_archivo or ".." in nombre_archivo or not nombre_archivo.endswith(".sql"):
        raise HTTPException(status_code=400, detail="Nombre de archivo inválido.")

    ruta = os.path.realpath(os.path.join(BACKUP_DIR, nombre_archivo))
    base = os.path.realpath(BACKUP_DIR)
    if not ruta.startswith(base + os.sep) or not os.path.isfile(ruta):
        set_flash(request, "error", "El archivo de respaldo no existe en el servidor.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    if os.path.getsize(ruta) > MAX_RESTORE_BYTES:
        set_flash(request, "error", "El archivo supera el límite máximo permitido de 50 MB.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    try:
        with open(ruta, "r", encoding="utf-8-sig") as f:
            contenido_sql = f.read()
        ejecutadas, respaldo_previo = await asyncio.to_thread(restaurar_base_datos_sync, contenido_sql)
    except ValueError as exc:
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/respaldos", status_code=303)
    except Exception as exc:
        logger.exception("Error restaurando base de datos desde archivo del servidor")
        set_flash(request, "error", f"No se pudo completar la restauración ({exc}).")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    return _finalizar_restauracion_respuesta(request, user, f"respaldo del servidor '{nombre_archivo}'", ejecutadas, respaldo_previo)

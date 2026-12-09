import asyncio
import calendar
import hmac
import logging
import math
import os
import queue
import re
import secrets
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Iterator, List, Optional
import bcrypt
import pymysql
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("vetslan")

PRECIO_SOCIO = 780
PRECIO_PAGO_UNICO = 2000
BACKUP_DIR = os.getenv("BACKUP_DIR", "/app/backups")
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
                    monto DECIMAL(10,2) NULL,
                    fecha_cobro DATETIME NULL,
                    cobrado_por VARCHAR(120) NULL,
                    FOREIGN KEY (paciente_id) REFERENCES pacientes(id) ON DELETE RESTRICT,
                    INDEX idx_paciente_estado (paciente_id, estado),
                    INDEX idx_paciente_estado_fecha (paciente_id, estado, fecha_suministro)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
            )
            if not _indice_existe(cursor, "suministros_medicamentos", "idx_paciente_estado_fecha"):
                cursor.execute(
                    "ALTER TABLE suministros_medicamentos ADD INDEX idx_paciente_estado_fecha (paciente_id, estado, fecha_suministro)"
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
def inicio(request: Request, q: str = "", tipo: str = ""):
    user, redir = exigir_sesion_get(request)
    if redir:
        return redir
    if user["rol"] == "SUPERADMIN":
        return RedirectResponse(url="/admin/usuarios", status_code=303)

    msg, error = pop_flash(request)
    termino = q.strip()
    tipo_filtro = tipo if (user["rol"] == "ADMIN" and tipo in ("SOCIO", "PAGO_UNICO")) else ""
    condiciones, parametros = [], []
    if termino:
        like = f"%{termino}%"
        condiciones.append("(p.nombre LIKE %s OR pr.nombre_completo LIKE %s OR pr.cedula LIKE %s OR pr.telefono LIKE %s)")
        parametros.extend([like, like, like, like])
    if tipo_filtro:
        condiciones.append("pr.tipo_cliente = %s")
        parametros.append(tipo_filtro)
    where_sql = f"WHERE {' AND '.join(condiciones)}" if condiciones else ""

    resumen_admin = None
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            if user["rol"] == "ADMIN":
                cursor.execute(
                    f"""SELECT p.id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                               pr.tipo_cliente, pr.fecha_ultimo_pago,
                               DATEDIFF(DATE_ADD(pr.fecha_ultimo_pago, INTERVAL 30 DAY), CURDATE()) AS dias_restantes
                        FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                        {where_sql} ORDER BY p.id DESC LIMIT 50""",
                    tuple(parametros),
                )
                pacientes = cursor.fetchall()
                for p in pacientes:
                    tarifa = PRECIO_SOCIO if p["tipo_cliente"] == "SOCIO" else PRECIO_PAGO_UNICO
                    p["tarifa"] = tarifa
                    p["saldo_pendiente"] = tarifa if p["dias_restantes"] < 0 else 0

                # Agregación SQL por propietario (evita full-table fetch en Python y doble conteo si un dueño tiene varias mascotas)
                cursor.execute(
                    """SELECT
                           COALESCE(SUM(CASE WHEN pr.tipo_cliente = 'SOCIO' AND pr.fecha_ultimo_pago >= DATE_SUB(CURDATE(), INTERVAL 30 DAY) THEN %s ELSE 0 END), 0) AS socios_vigentes,
                           COALESCE(SUM(CASE WHEN pr.tipo_cliente = 'SOCIO' AND pr.fecha_ultimo_pago < DATE_SUB(CURDATE(), INTERVAL 30 DAY) THEN %s ELSE 0 END), 0) AS socios_vencidos,
                           COALESCE(SUM(CASE WHEN pr.tipo_cliente != 'SOCIO' AND pr.fecha_ultimo_pago >= DATE_SUB(CURDATE(), INTERVAL 30 DAY) THEN %s ELSE 0 END), 0) AS unico_vigente,
                           COALESCE(SUM(CASE WHEN pr.tipo_cliente != 'SOCIO' AND pr.fecha_ultimo_pago < DATE_SUB(CURDATE(), INTERVAL 30 DAY) THEN %s ELSE 0 END), 0) AS unico_vencido
                       FROM propietarios pr
                       WHERE EXISTS (SELECT 1 FROM pacientes p WHERE p.propietario_id = pr.id)""",
                    (PRECIO_SOCIO, PRECIO_SOCIO, PRECIO_PAGO_UNICO, PRECIO_PAGO_UNICO),
                )
                totales = cursor.fetchone() or {}
                socios_vigentes = int(totales.get("socios_vigentes") or 0)
                socios_vencidos = int(totales.get("socios_vencidos") or 0)
                unico_vigente = int(totales.get("unico_vigente") or 0)
                unico_vencido = int(totales.get("unico_vencido") or 0)

                # Consulta sargable usando idx_fecha_ultimo_pago y agrupada por propietario
                cursor.execute(
                    """SELECT MIN(p.id) AS id,
                              GROUP_CONCAT(p.nombre ORDER BY p.id ASC SEPARATOR ', ') AS mascota,
                              pr.nombre_completo AS dueno,
                              pr.telefono,
                              pr.tipo_cliente,
                              DATEDIFF(DATE_ADD(pr.fecha_ultimo_pago, INTERVAL 30 DAY), CURDATE()) AS dias_restantes
                       FROM propietarios pr
                       INNER JOIN pacientes p ON p.propietario_id = pr.id
                       WHERE pr.fecha_ultimo_pago <= DATE_SUB(CURDATE(), INTERVAL 25 DAY)
                       GROUP BY pr.id, pr.nombre_completo, pr.telefono, pr.tipo_cliente, pr.fecha_ultimo_pago
                       ORDER BY pr.fecha_ultimo_pago ASC
                       LIMIT 50"""
                )
                para_avisar = []
                for item in cursor.fetchall():
                    tarifa = PRECIO_SOCIO if item["tipo_cliente"] == "SOCIO" else PRECIO_PAGO_UNICO
                    para_avisar.append(
                        {
                            "id": item["id"],
                            "mascota": item["mascota"],
                            "dueno": item["dueno"],
                            "telefono": item["telefono"],
                            "tipo_cliente": item["tipo_cliente"],
                            "dias_restantes": item["dias_restantes"],
                            "monto": tarifa,
                        }
                    )

                resumen_admin = {
                    "socios_vigentes": socios_vigentes,
                    "socios_vencidos": socios_vencidos,
                    "unico_vigente": unico_vigente,
                    "unico_vencido": unico_vencido,
                    "total_vigente": socios_vigentes + unico_vigente,
                    "total_pendiente": socios_vencidos + unico_vencido,
                    "para_avisar": para_avisar,
                }
            else:
                cursor.execute(
                    f"""SELECT p.id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono
                        FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                        {where_sql} ORDER BY p.id DESC LIMIT 50""",
                    tuple(parametros),
                )
                pacientes = cursor.fetchall()

    return render_template(
        request,
        "index.html",
        {
            "user": user,
            "pacientes": pacientes,
            "resumen_admin": resumen_admin,
            "q": termino,
            "tipo": tipo_filtro,
            "msg": msg,
            "error": error,
            "hoy": date.today().isoformat(),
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
    nombre: str = Form(..., min_length=1, max_length=80),
    especie: str = Form(..., min_length=2, max_length=50),
    raza: str = Form("Mestizo", max_length=80),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    tipo_valido = tipo_cliente if tipo_cliente in ("SOCIO", "PAGO_UNICO") else "PAGO_UNICO"
    cedula_limpia = dueno_cedula.strip()
    dueno_limpio = dueno_nombre.strip()
    tel_limpio = dueno_telefono.strip()
    nombre_limpio = nombre.strip()
    especie_limpia = especie.strip()
    raza_limpia = raza.strip() or "Mestizo"

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            # Reutilizar propietario si ya existe con la misma C.I. para evitar duplicados
            cursor.execute("SELECT id FROM propietarios WHERE cedula = %s LIMIT 1", (cedula_limpia,))
            existente = cursor.fetchone()
            if existente:
                propietario_id = existente["id"]
                cursor.execute(
                    """UPDATE propietarios
                       SET nombre_completo = %s, telefono = %s, tipo_cliente = %s, fecha_ultimo_pago = %s
                       WHERE id = %s""",
                    (dueno_limpio, tel_limpio, tipo_valido, fecha_ultimo_pago, propietario_id),
                )
            else:
                cursor.execute(
                    "INSERT INTO propietarios (nombre_completo, cedula, telefono, tipo_cliente, fecha_ultimo_pago) VALUES (%s, %s, %s, %s, %s)",
                    (dueno_limpio, cedula_limpia, tel_limpio, tipo_valido, fecha_ultimo_pago),
                )
                propietario_id = cursor.lastrowid

            cursor.execute(
                "INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas) VALUES (%s, %s, %s, %s, '')",
                (propietario_id, nombre_limpio, especie_limpia, raza_limpia),
            )
            paciente_id = cursor.lastrowid
            registrar_auditoria(
                cursor,
                request,
                user,
                "CREAR_PACIENTE",
                f"Alta paciente #{paciente_id} '{nombre_limpio}' ({especie_limpia}) - Propietario #{propietario_id}: {dueno_limpio} (C.I. {cedula_limpia}) - Plan: {tipo_valido}",
            )
        conn.commit()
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
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            if user["rol"] == "ADMIN":
                cursor.execute(
                    """SELECT p.id, p.propietario_id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                              pr.tipo_cliente, pr.fecha_ultimo_pago,
                              DATEDIFF(DATE_ADD(pr.fecha_ultimo_pago, INTERVAL 30 DAY), CURDATE()) AS dias_restantes
                       FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id WHERE p.id = %s""",
                    (paciente_id,),
                )
                paciente = cursor.fetchone()
                if not paciente:
                    raise HTTPException(status_code=404, detail="Paciente no encontrado")
                historias = []
                cursor.execute(
                    """SELECT * FROM suministros_medicamentos
                       WHERE paciente_id = %s
                       ORDER BY (estado = 'PENDIENTE') DESC, fecha_suministro DESC
                       LIMIT 100""",
                    (paciente_id,),
                )
                suministros = cursor.fetchall()
            else:
                cursor.execute(
                    """SELECT p.id, p.propietario_id, p.nombre, p.especie, p.raza, p.alergias_notas,
                              pr.nombre_completo AS dueno, pr.cedula, pr.telefono
                       FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id WHERE p.id = %s""",
                    (paciente_id,),
                )
                paciente = cursor.fetchone()
                if not paciente:
                    raise HTTPException(status_code=404, detail="Paciente no encontrado")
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
                       WHERE paciente_id = %s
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
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    tipo_valido = tipo_cliente if tipo_cliente in ("SOCIO", "PAGO_UNICO") else "PAGO_UNICO"
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM pacientes WHERE id = %s AND propietario_id = %s LIMIT 1",
                (paciente_id, propietario_id),
            )
            if not cursor.fetchone():
                raise HTTPException(status_code=404, detail="Relación paciente/propietario no encontrada.")

            cursor.execute(
                "UPDATE propietarios SET fecha_ultimo_pago = CURDATE(), tipo_cliente = %s WHERE id = %s",
                (tipo_valido, propietario_id),
            )
            if cursor.rowcount > 0:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "RENOVAR_PLAN",
                    f"Renovó pago por 30 días para paciente #{paciente_id} (propietario #{propietario_id}) - Plan: {tipo_valido}",
                )
        conn.commit()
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
                tipo_valido = t if t in ("Inyección", "Pastillas", "Otro") else "Otro"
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

    tipo_valido = tipo if tipo in ("Inyección", "Pastillas", "Otro") else "Otro"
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
    monto: float = Form(..., ge=0, le=99999999.99),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    if not math.isfinite(monto):
        raise HTTPException(status_code=400, detail="Monto inválido.")

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """UPDATE suministros_medicamentos
                   SET estado = 'COBRADO', monto = %s, fecha_cobro = NOW(), cobrado_por = %s
                   WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'""",
                (round(monto, 2), user["nombre_completo"], suministro_id, paciente_id),
            )
            if cursor.rowcount > 0:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "COBRO_MED",
                    f"Cobró ${monto:.2f} por suministro #{suministro_id} del paciente #{paciente_id}",
                )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/editar-cobro")
def editar_cobro_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    monto: float = Form(..., ge=0, le=99999999.99),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    if not math.isfinite(monto):
        raise HTTPException(status_code=400, detail="Monto inválido.")

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT monto FROM suministros_medicamentos WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'",
                (suministro_id, paciente_id),
            )
            previo = cursor.fetchone()
            if previo:
                cursor.execute(
                    """UPDATE suministros_medicamentos
                       SET monto = %s, fecha_cobro = NOW(), cobrado_por = %s
                       WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'""",
                    (round(monto, 2), user["nombre_completo"], suministro_id, paciente_id),
                )
                if cursor.rowcount > 0:
                    anterior_txt = f"${previo['monto']:.2f}" if previo["monto"] is not None else "N/A"
                    registrar_auditoria(
                        cursor,
                        request,
                        user,
                        "EDITAR_COBRO",
                        f"Corrigió cobro del suministro #{suministro_id} (paciente #{paciente_id}) de {anterior_txt} a ${monto:.2f}",
                    )
        conn.commit()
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

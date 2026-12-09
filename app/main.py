import os
import asyncio
import secrets
import time
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Optional, List
import bcrypt
import pymysql
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

PRECIO_SOCIO = 780
PRECIO_PAGO_UNICO = 2000

BASE_DIR = Path(__file__).resolve().parent          # .../app
PROJECT_DIR = BASE_DIR.parent                        # raíz del proyecto
BACKUP_DIR = os.environ.get("BACKUP_DIR", "/app/backups")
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


def obtener_conexion(timeout: int = 10):
    return pymysql.connect(
        host=os.getenv("DB_HOST", "db"),
        user=os.getenv("DB_USER"),
        password=_password_db(),
        database=os.getenv("DB_NAME"),
        charset="utf8mb4",
        connect_timeout=timeout,
        cursorclass=pymysql.cursors.DictCursor,
    )


def obtener_conexion_con_reintentos(intentos: int = 15, espera: float = 2.0):
    """Conecta reintentando con espera creciente.

    Necesario porque `depends_on: condition: service_healthy` no es respetado
    por podman-compose (lo traduce a --requires, que solo ordena el arranque),
    por lo que la app puede iniciar antes de que MariaDB acepte conexiones.
    """
    ultimo_error: Optional[Exception] = None
    for intento in range(1, intentos + 1):
        try:
            return obtener_conexion()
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
            print(f"[bd] intento {intento}/{intentos} fallido: {exc}", flush=True)
            time.sleep(min(espera * intento, 10))
    raise RuntimeError(
        f"No se pudo conectar con la base de datos tras {intentos} intentos: {ultimo_error}"
    )


def obtener_ip(request: Request) -> str:
    """IP real del cliente.

    `X-Forwarded-For` sólo se toma en cuenta si la conexión viene de un proxy
    local. Sin esa validación cualquier cliente podría falsificar la IP
    registrada en la auditoría.
    """
    peer = request.client.host if request.client else ""
    if peer in ("127.0.0.1", "::1", "localhost"):
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return peer or "desconocida"


def obtener_equipo(request: Request) -> str:
    equipo_id = getattr(request.state, "equipo_id", None) or request.cookies.get("vet_equipo") or "PC-DESCONOCIDO"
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

    return f"{equipo_id} ({so} / {nav})"


def registrar_auditoria(cursor, request: Request, user: dict, accion: str, detalle: str):
    cursor.execute(
        """INSERT INTO auditoria_logs (usuario, rol, accion, detalle, ip_origen, equipo)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (
            f"{user['nombre_completo']} ({user['username']})",
            user["rol"],
            accion,
            detalle,
            obtener_ip(request),
            obtener_equipo(request),
        ),
    )


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verificar_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))


def _ejecutar_script_sql(cursor, ruta: Path) -> int:
    """Ejecuta un .sql dividiéndolo por ';' (los scripts del proyecto son
    sentencias simples, sin procedimientos almacenados)."""
    if not ruta.is_file():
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


def _columna_existe(cursor, tabla: str, columna: str) -> bool:
    cursor.execute(
        """SELECT COUNT(*) AS n FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s""",
        (tabla, columna),
    )
    fila = cursor.fetchone()
    return bool(fila and fila["n"])


def inicializar_usuarios_por_defecto():
    conn = obtener_conexion_con_reintentos()
    try:
        with conn.cursor() as cursor:
            # El esquema base se (re)crea en cada arranque: la app no depende
            # de que el script de inicialización del volumen se haya aplicado.
            _ejecutar_script_sql(cursor, SCHEMA_FILE)

            cursor.execute(
                "SELECT DATA_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'usuarios' AND COLUMN_NAME = 'rol'"
            )
            tipo_rol = cursor.fetchone()
            if tipo_rol and tipo_rol["DATA_TYPE"] == "enum":
                cursor.execute("ALTER TABLE usuarios MODIFY COLUMN rol VARCHAR(20) NOT NULL")

            if not _columna_existe(cursor, "usuarios", "debe_cambiar_password"):
                cursor.execute(
                    "ALTER TABLE usuarios ADD COLUMN debe_cambiar_password TINYINT(1) NOT NULL DEFAULT 0"
                )

            if not _columna_existe(cursor, "historias_clinicas", "alimento_racion"):
                cursor.execute(
                    "ALTER TABLE historias_clinicas ADD COLUMN alimento_racion VARCHAR(255) NULL"
                )

            cursor.execute("SELECT id FROM usuarios WHERE rol = 'SUPERADMIN' LIMIT 1")
            if not cursor.fetchone():
                cursor.execute("SELECT id FROM usuarios WHERE username = 'admin' LIMIT 1")
                existente = cursor.fetchone()
                if existente:
                    cursor.execute(
                        "UPDATE usuarios SET password_hash = %s, rol = 'SUPERADMIN', debe_cambiar_password = 1 WHERE id = %s",
                        (hash_password("admin"), existente["id"]),
                    )
                else:
                    cursor.execute(
                        "INSERT INTO usuarios (username, password_hash, nombre_completo, rol, debe_cambiar_password) VALUES (%s, %s, %s, %s, 1)",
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
                    INDEX idx_paciente_estado (paciente_id, estado)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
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
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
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
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
            )
            cursor.execute(
                "INSERT IGNORE INTO config_respaldos (id, activo, frecuencia, hora_programada) VALUES (1, 0, 'DIARIO', '23:00')"
            )
        conn.commit()
    finally:
        conn.close()


def generar_sql_respaldo() -> str:
    conn = obtener_conexion()
    lineas = [
        f"-- Respaldo VetsLAN generado el {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "SET FOREIGN_KEY_CHECKS=0;",
        "",
    ]
    try:
        with conn.cursor() as cursor:
            cursor.execute("SHOW TABLES")
            tablas = [list(r.values())[0] for r in cursor.fetchall()]
            for tabla in tablas:
                cursor.execute(f"SHOW CREATE TABLE `{tabla}`")
                create_sql = cursor.fetchone()["Create Table"]
                lineas.append(f"DROP TABLE IF EXISTS `{tabla}`;")
                lineas.append(f"{create_sql};")
                cursor.execute(f"SELECT * FROM `{tabla}`")
                filas = cursor.fetchall()
                for fila in filas:
                    cols = ", ".join(f"`{c}`" for c in fila.keys())
                    vals = ", ".join(conn.escape(v) for v in fila.values())
                    lineas.append(f"INSERT INTO `{tabla}` ({cols}) VALUES ({vals});")
                lineas.append("")
    finally:
        conn.close()
    lineas.append("SET FOREIGN_KEY_CHECKS=1;")
    return "\n".join(lineas)


def _directorio_respaldo_utilizable() -> bool:
    """Comprueba (y prepara) el directorio de respaldos."""
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        prueba = os.path.join(BACKUP_DIR, ".prueba_escritura")
        with open(prueba, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(prueba)
        return True
    except Exception as exc:
        print(f"[respaldos] AVISO: {BACKUP_DIR} no es escribible ({exc}). "
              "Los respaldos automáticos no se podrán guardar.", flush=True)
        return False


def _ejecutar_respaldo_programado() -> None:
    """Lógica del respaldo programado (bloqueante: se ejecuta en un hilo)."""
    ahora = datetime.now()
    hora_actual = ahora.strftime("%H:%M")
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM config_respaldos WHERE id = 1")
            cfg = cursor.fetchone()
            if not cfg or not cfg["activo"] or cfg["hora_programada"] != hora_actual:
                return
            if cfg["ultimo_respaldo"] and cfg["ultimo_respaldo"].strftime("%Y-%m-%d %H:%M") == ahora.strftime("%Y-%m-%d %H:%M"):
                return

            freq = cfg["frecuencia"]
            f_prog = cfg["fecha_programada"]
            debe_ejecutar = (
                freq == "DIARIO"
                or (freq == "FECHA_UNICA" and f_prog == ahora.date())
                or (freq == "SEMANAL" and f_prog and f_prog.weekday() == ahora.weekday())
                or (freq == "MENSUAL" and f_prog and f_prog.day == ahora.day)
            )
            if not debe_ejecutar:
                return

            nombre_archivo = f"respaldo_auto_{ahora.strftime('%Y%m%d_%H%M%S')}.sql"
            ruta = os.path.join(BACKUP_DIR, nombre_archivo)
            with open(ruta, "w", encoding="utf-8") as f:
                f.write(generar_sql_respaldo())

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
        print(f"[respaldos] respaldo generado: {nombre_archivo}", flush=True)
    finally:
        conn.close()


async def tarea_respaldos_programados():
    while True:
        await asyncio.sleep(60)
        try:
            await asyncio.to_thread(_ejecutar_respaldo_programado)
        except Exception as exc:
            # Antes los errores se silenciaban con `pass` y los respaldos
            # automáticos fallaban sin dejar rastro alguno.
            print(f"[respaldos] error en el ciclo de respaldo: {exc}", flush=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    inicializar_usuarios_por_defecto()
    _directorio_respaldo_utilizable()
    tarea = asyncio.create_task(tarea_respaldos_programados())
    yield
    tarea.cancel()


# Sin SECRET_KEY las sesiones quedarían firmadas con una clave pública
# conocida, por lo que es preferible no arrancar antes de avisarlo.
SECRET_KEY = os.getenv("SECRET_KEY", "")
if not SECRET_KEY or SECRET_KEY == "clave-temporal-cambiar-en-env":
    raise RuntimeError(
        "Falta SECRET_KEY en el archivo .env. Genera una con:\n"
        "  python3 -c \"import secrets; print(secrets.token_hex(32))\""
    )

app = FastAPI(title="Sistema Veterinario", lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    session_cookie="vet_session",
    same_site="lax",
    https_only=False,
)
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


@app.middleware("http")
async def agregar_cabeceras_seguridad(request: Request, call_next):
    equipo_id = request.cookies.get("vet_equipo")
    es_nuevo = False
    if not equipo_id:
        equipo_id = f"PC-{secrets.token_hex(2).upper()}"
        es_nuevo = True
    request.state.equipo_id = equipo_id

    response = await call_next(request)
    if es_nuevo:
        response.set_cookie(
            key="vet_equipo",
            value=equipo_id,
            max_age=60 * 60 * 24 * 365 * 5,
            httponly=True,
            samesite="lax",
        )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def usuario_actual(request: Request) -> Optional[dict]:
    return request.session.get("user")


@app.get("/login", response_class=HTMLResponse)
def vista_login(request: Request, error: str = ""):
    if usuario_actual(request):
        return RedirectResponse(url="/", status_code=303)
    return templates.TemplateResponse("login.html", {"request": request, "error": error})


@app.post("/login")
def procesar_login(request: Request, username: str = Form(...), password: str = Form(...)):
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM usuarios WHERE username = %s AND activo = 1", (username.strip(),))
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
                conn.commit()
            else:
                user_dict = None
                # Los intentos fallidos también quedan registrados.
                registrar_auditoria(
                    cursor, request,
                    {
                        "nombre_completo": username.strip() or "(desconocido)",
                        "username": username.strip() or "(desconocido)",
                        "rol": "DESCONOCIDO",
                    },
                    "LOGIN_FALLIDO",
                    "Intento de inicio de sesión con usuario o contraseña incorrectos.",
                )
                conn.commit()
    finally:
        conn.close()

    if not user_dict:
        return templates.TemplateResponse("login.html", {"request": request, "error": "Usuario o contraseña incorrectos."}, status_code=401)

    request.session["user"] = user_dict
    if user_dict["debe_cambiar_password"]:
        return RedirectResponse(url="/cambiar-password", status_code=303)
    if user_dict["rol"] == "SUPERADMIN":
        return RedirectResponse(url="/admin/usuarios", status_code=303)
    return RedirectResponse(url="/", status_code=303)


@app.post("/logout")
def cerrar_sesion(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login", status_code=303)


@app.get("/", response_class=HTMLResponse)
def inicio(request: Request, q: str = "", tipo: str = ""):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] == "SUPERADMIN":
        return RedirectResponse(url="/admin/usuarios", status_code=303)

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
    conn = obtener_conexion()
    try:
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

                cursor.execute(
                    """SELECT p.id, p.nombre, pr.nombre_completo AS dueno, pr.telefono, pr.tipo_cliente, pr.fecha_ultimo_pago,
                              DATEDIFF(DATE_ADD(pr.fecha_ultimo_pago, INTERVAL 30 DAY), CURDATE()) AS dias_restantes
                       FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                       ORDER BY dias_restantes ASC"""
                )
                todos = cursor.fetchall()
                socios_vigentes = socios_vencidos = unico_vigente = unico_vencido = 0
                para_avisar = []
                for item in todos:
                    es_socio = item["tipo_cliente"] == "SOCIO"
                    tarifa = PRECIO_SOCIO if es_socio else PRECIO_PAGO_UNICO
                    dias = item["dias_restantes"]
                    if es_socio:
                        if dias >= 0: socios_vigentes += tarifa
                        else: socios_vencidos += tarifa
                    else:
                        if dias >= 0: unico_vigente += tarifa
                        else: unico_vencido += tarifa
                    if dias <= 5:
                        para_avisar.append({
                            "id": item["id"],
                            "mascota": item["nombre"],
                            "dueno": item["dueno"],
                            "telefono": item["telefono"],
                            "tipo_cliente": item["tipo_cliente"],
                            "dias_restantes": dias,
                            "monto": tarifa,
                        })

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
    finally:
        conn.close()

    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "user": user,
            "pacientes": pacientes,
            "resumen_admin": resumen_admin,
            "q": termino,
            "tipo": tipo_filtro,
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
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado: solo administración puede registrar altas y pagos.")

    tipo_valido = tipo_cliente if tipo_cliente in ("SOCIO", "PAGO_UNICO") else "PAGO_UNICO"
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO propietarios (nombre_completo, cedula, telefono, tipo_cliente, fecha_ultimo_pago) VALUES (%s, %s, %s, %s, %s)",
                (dueno_nombre.strip(), dueno_cedula.strip(), dueno_telefono.strip(), tipo_valido, fecha_ultimo_pago),
            )
            propietario_id = cursor.lastrowid
            cursor.execute(
                "INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas) VALUES (%s, %s, %s, %s, '')",
                (propietario_id, nombre.strip(), especie.strip(), raza.strip() or "Mestizo"),
            )
            paciente_id = cursor.lastrowid
            registrar_auditoria(
                cursor, request, user, "CREAR_PACIENTE",
                f"Alta paciente #{paciente_id} '{nombre.strip()}' ({especie.strip()}) - Propietario: {dueno_nombre.strip()} (C.I. {dueno_cedula.strip()}) - Plan: {tipo_valido}",
            )
        conn.commit()
    finally:
        conn.close()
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
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado: solo administración puede editar datos del paciente.")

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            # El propietario se deduce del paciente: aceptar el id del
            # formulario permitiría modificar los datos de otro dueño.
            cursor.execute("SELECT propietario_id FROM pacientes WHERE id = %s", (paciente_id,))
            vinculo = cursor.fetchone()
            if not vinculo:
                raise HTTPException(status_code=404, detail="Paciente no encontrado")
            propietario_id = vinculo["propietario_id"]

            cursor.execute(
                "UPDATE propietarios SET nombre_completo = %s, cedula = %s, telefono = %s WHERE id = %s",
                (dueno_nombre.strip(), dueno_cedula.strip(), dueno_telefono.strip(), propietario_id),
            )
            cursor.execute(
                "UPDATE pacientes SET nombre = %s, especie = %s, raza = %s WHERE id = %s",
                (nombre.strip(), especie.strip(), raza.strip() or "Mestizo", paciente_id),
            )
            registrar_auditoria(
                cursor, request, user, "EDITAR_PACIENTE",
                f"Editó datos de paciente #{paciente_id} ('{nombre.strip()}', {especie.strip()}) / Propietario: {dueno_nombre.strip()} (C.I. {dueno_cedula.strip()}, Tel: {dueno_telefono.strip()})",
            )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.get("/paciente/{paciente_id}", response_class=HTMLResponse)
def ver_paciente(request: Request, paciente_id: int, ver_todo: int = 0):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    conn = obtener_conexion()
    try:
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
                    cursor.execute("SELECT * FROM historias_clinicas WHERE paciente_id = %s AND fecha_consulta >= DATE_SUB(CURDATE(), INTERVAL 5 YEAR) ORDER BY fecha_consulta DESC, id DESC", (paciente_id,))
                historias = cursor.fetchall()

            cursor.execute(
                """SELECT * FROM suministros_medicamentos
                   WHERE paciente_id = %s
                   ORDER BY (estado = 'PENDIENTE') DESC, fecha_suministro DESC""",
                (paciente_id,),
            )
            suministros = cursor.fetchall()
    finally:
        conn.close()

    return templates.TemplateResponse(
        "paciente.html",
        {
            "request": request,
            "user": user,
            "paciente": paciente,
            "historias": historias,
            "suministros": suministros,
            "ver_todo": ver_todo,
            "hoy": date.today().isoformat(),
        },
    )


@app.post("/propietario/{propietario_id}/renovar")
def renovar_pago(request: Request, propietario_id: int, paciente_id: int = Form(...), tipo_cliente: str = Form("PAGO_UNICO")):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado: solo administración puede gestionar pagos.")

    tipo_valido = tipo_cliente if tipo_cliente in ("SOCIO", "PAGO_UNICO") else "PAGO_UNICO"
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("UPDATE propietarios SET fecha_ultimo_pago = CURDATE(), tipo_cliente = %s WHERE id = %s", (tipo_valido, propietario_id))
            registrar_auditoria(
                cursor, request, user, "RENOVAR_PLAN",
                f"Renovó pago por 30 días para paciente #{paciente_id} (propietario #{propietario_id}) - Plan: {tipo_valido}",
            )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/paciente/{paciente_id}/alerta")
def actualizar_alerta(request: Request, paciente_id: int, alergias_notas: str = Form("", max_length=255)):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "VET":
        raise HTTPException(status_code=403, detail="Acceso denegado: solo veterinarios pueden editar alertas médicas.")

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("UPDATE pacientes SET alergias_notas = %s WHERE id = %s", (alergias_notas.strip(), paciente_id))
            registrar_auditoria(
                cursor, request, user, "EDITAR_ALERTA",
                f"Actualizó alerta médica del paciente #{paciente_id}: '{alergias_notas.strip()}'",
            )
        conn.commit()
    finally:
        conn.close()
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
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "VET":
        raise HTTPException(status_code=403, detail="Acceso denegado: solo el personal veterinario puede registrar historias clínicas.")

    peso_valor = float(peso_kg) if peso_kg and peso_kg.strip() else None
    alimento_valor = alimento_racion.strip()[:255] if alimento_racion and alimento_racion.strip() else None
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO historias_clinicas (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg, alimento_racion, veterinario_nombre) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (paciente_id, fecha_consulta, motivo.strip(), diagnostico.strip(), tratamiento.strip(), peso_valor, alimento_valor, user["nombre_completo"]),
            )
            historia_id = cursor.lastrowid
            registrar_auditoria(
                cursor, request, user, "CREAR_HISTORIA",
                f"Agregó evolución #{historia_id} al paciente #{paciente_id} (Motivo: {motivo.strip()})",
            )
        conn.commit()
    finally:
        conn.close()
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
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "VET":
        raise HTTPException(status_code=403, detail="Acceso denegado: solo el personal veterinario puede editar historias clínicas.")

    peso_valor = float(peso_kg) if peso_kg and peso_kg.strip() else None
    alimento_valor = alimento_racion.strip()[:255] if alimento_racion and alimento_racion.strip() else None
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """UPDATE historias_clinicas
                   SET fecha_consulta = %s, motivo = %s, diagnostico = %s, tratamiento = %s, peso_kg = %s, alimento_racion = %s
                   WHERE id = %s AND paciente_id = %s""",
                (fecha_consulta, motivo.strip(), diagnostico.strip(), tratamiento.strip(), peso_valor, alimento_valor, historia_id, paciente_id),
            )
            registrar_auditoria(
                cursor, request, user, "EDITAR_HISTORIA",
                f"Editó evolución #{historia_id} del paciente #{paciente_id} (Motivo: {motivo.strip()})",
            )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/paciente/{paciente_id}/medicamento")
def suministrar_medicamento(
    request: Request,
    paciente_id: int,
    tipo: List[str] = Form(...),
    medicamento: List[str] = Form(...),
    cantidad: List[str] = Form(...),
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "VET":
        raise HTTPException(status_code=403, detail="Solo los veterinarios pueden suministrar medicamentos.")

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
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
                    cursor, request, user, "SUMINISTRAR_MED",
                    f"Suministro #{suministro_id} al paciente #{paciente_id}: [{tipo_valido}] {med_limpio} ({cant_limpio})",
                )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/editar")
def editar_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    tipo: str = Form(...),
    medicamento: str = Form(..., min_length=2, max_length=150),
    cantidad: str = Form(..., min_length=1, max_length=80),
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "VET":
        raise HTTPException(status_code=403, detail="Solo los veterinarios pueden editar medicamentos suministrados.")

    tipo_valido = tipo if tipo in ("Inyección", "Pastillas", "Otro") else "Otro"
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """UPDATE suministros_medicamentos
                   SET tipo = %s, medicamento = %s, cantidad = %s
                   WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'""",
                (tipo_valido, medicamento.strip(), cantidad.strip(), suministro_id, paciente_id),
            )
            registrar_auditoria(
                cursor, request, user, "EDITAR_MED",
                f"Editó suministro pendiente #{suministro_id} del paciente #{paciente_id}: [{tipo_valido}] {medicamento.strip()} ({cantidad.strip()})",
            )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/eliminar")
def eliminar_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "VET":
        raise HTTPException(status_code=403, detail="Solo los veterinarios pueden eliminar medicamentos pendientes.")

    conn = obtener_conexion()
    try:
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
                registrar_auditoria(
                    cursor, request, user, "ELIMINAR_MED",
                    f"Eliminó suministro pendiente #{suministro_id} del paciente #{paciente_id}: [{item['tipo']}] {item['medicamento']} ({item['cantidad']})",
                )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/cobrar")
def cobrar_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    monto: float = Form(..., ge=0),
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Solo administración puede cobrar medicamentos.")

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """UPDATE suministros_medicamentos
                   SET estado = 'COBRADO', monto = %s, fecha_cobro = NOW(), cobrado_por = %s
                   WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'""",
                (monto, user["nombre_completo"], suministro_id, paciente_id),
            )
            registrar_auditoria(
                cursor, request, user, "COBRO_MED",
                f"Cobró ${monto:.2f} por suministro #{suministro_id} del paciente #{paciente_id}",
            )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/editar-cobro")
def editar_cobro_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    monto: float = Form(..., ge=0),
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Solo administración puede corregir cobros.")

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT monto FROM suministros_medicamentos WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'",
                (suministro_id, paciente_id),
            )
            previo = cursor.fetchone()
            cursor.execute(
                """UPDATE suministros_medicamentos
                   SET monto = %s, fecha_cobro = NOW(), cobrado_por = %s
                   WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'""",
                (monto, user["nombre_completo"], suministro_id, paciente_id),
            )
            anterior_txt = f"${previo['monto']:.2f}" if previo and previo["monto"] is not None else "N/A"
            registrar_auditoria(
                cursor, request, user, "EDITAR_COBRO",
                f"Corrigió cobro del suministro #{suministro_id} (paciente #{paciente_id}) de {anterior_txt} a ${monto:.2f}",
            )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.post("/medicamento/{suministro_id}/devolver")
def devolver_cobro_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "ADMIN":
        raise HTTPException(status_code=403, detail="Solo administración puede registrar devoluciones.")

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT monto, medicamento FROM suministros_medicamentos "
                "WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'",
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
                registrar_auditoria(
                    cursor, request, user, "DEVOLUCION_MED",
                    f"Registró devolución de ${item['monto']:.2f} por suministro #{suministro_id} ('{item['medicamento']}') del paciente #{paciente_id}",
                )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.get("/cambiar-password", response_class=HTMLResponse)
def vista_cambiar_password(request: Request, error: str = ""):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    return templates.TemplateResponse("cambiar_password.html", {"request": request, "error": error})


@app.post("/cambiar-password")
def procesar_cambiar_password(
    request: Request,
    nueva_password: str = Form(..., min_length=6),
    confirmar_password: str = Form(..., min_length=6),
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if nueva_password != confirmar_password:
        return templates.TemplateResponse("cambiar_password.html", {"request": request, "error": "Las contraseñas no coinciden."}, status_code=400)

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE usuarios SET password_hash = %s, debe_cambiar_password = 0 WHERE id = %s",
                (hash_password(nueva_password), user["id"]),
            )
            registrar_auditoria(cursor, request, user, "CAMBIAR_PASSWORD", "El usuario actualizó su contraseña.")
        conn.commit()
    finally:
        conn.close()

    user["debe_cambiar_password"] = False
    request.session["user"] = user
    destino = "/admin/usuarios" if user["rol"] == "SUPERADMIN" else "/"
    return RedirectResponse(url=destino, status_code=303)


@app.get("/admin/usuarios", response_class=HTMLResponse)
def panel_admin_usuarios(request: Request, msg: str = "", error: str = ""):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user.get("debe_cambiar_password"):
        return RedirectResponse(url="/cambiar-password", status_code=303)
    if user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso exclusivo para administradores del sistema.")

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, username, nombre_completo, rol FROM usuarios ORDER BY id ASC")
            usuarios = cursor.fetchall()
    finally:
        conn.close()

    # La clave temporal se consume al mostrarse: no queda guardada.
    clave_temporal = request.session.pop("clave_temporal", None)

    return templates.TemplateResponse(
        "admin_usuarios.html",
        {
            "request": request,
            "user": user,
            "usuarios": usuarios,
            "msg": msg,
            "error": error,
            "clave_temporal": clave_temporal,
        },
    )


@app.get("/admin/auditoria", response_class=HTMLResponse)
def panel_auditoria(request: Request, accion: str = "", q: str = ""):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user.get("debe_cambiar_password"):
        return RedirectResponse(url="/cambiar-password", status_code=303)
    if user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso exclusivo para administradores del sistema.")

    condiciones, params = [], []
    if accion.strip():
        condiciones.append("accion = %s")
        params.append(accion.strip())
    if q.strip():
        like = f"%{q.strip()}%"
        condiciones.append("(usuario LIKE %s OR detalle LIKE %s OR ip_origen LIKE %s OR equipo LIKE %s)")
        params.extend([like, like, like, like])
    where_sql = f"WHERE {' AND '.join(condiciones)}" if condiciones else ""

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"SELECT * FROM auditoria_logs {where_sql} ORDER BY id DESC LIMIT 250",
                tuple(params),
            )
            logs = cursor.fetchall()
            cursor.execute("SELECT DISTINCT accion FROM auditoria_logs ORDER BY accion ASC")
            acciones = [r["accion"] for r in cursor.fetchall()]
    finally:
        conn.close()

    return templates.TemplateResponse(
        "admin_auditoria.html",
        {"request": request, "user": user, "logs": logs, "acciones": acciones, "accion_sel": accion.strip(), "q": q.strip()},
    )


@app.post("/admin/usuarios/nuevo")
def crear_usuario_admin(
    request: Request,
    username: str = Form(..., min_length=3, max_length=50),
    nombre_completo: str = Form(..., min_length=2, max_length=120),
    password: str = Form(..., min_length=4),
    rol: str = Form(...),
):
    user = usuario_actual(request)
    if not user or user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado.")
    if rol not in ("ADMIN", "VET"):
        return RedirectResponse(url="/admin/usuarios?error=Rol+inválido", status_code=303)

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO usuarios (username, password_hash, nombre_completo, rol, debe_cambiar_password) VALUES (%s, %s, %s, %s, 0)",
                (username.strip(), hash_password(password), nombre_completo.strip(), rol),
            )
            registrar_auditoria(cursor, request, user, "CREAR_USUARIO", f"Creó usuario '{username.strip()}' ({nombre_completo.strip()}) con rol {rol}")
        conn.commit()
    except pymysql.err.IntegrityError:
        return RedirectResponse(url="/admin/usuarios?error=Ese+usuario+ya+existe", status_code=303)
    finally:
        conn.close()

    return RedirectResponse(url="/admin/usuarios?msg=Usuario+creado+correctamente", status_code=303)


@app.post("/admin/usuarios/{usuario_id}/nombre")
def editar_nombre_usuario(
    request: Request,
    usuario_id: int,
    nombre_completo: str = Form(..., min_length=2, max_length=120),
):
    user = usuario_actual(request)
    if not user or user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    nuevo_nombre = nombre_completo.strip()
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT username, nombre_completo FROM usuarios WHERE id = %s", (usuario_id,))
            objetivo = cursor.fetchone()
            if not objetivo:
                return RedirectResponse(url="/admin/usuarios?error=Usuario+no+encontrado", status_code=303)

            cursor.execute("UPDATE usuarios SET nombre_completo = %s WHERE id = %s", (nuevo_nombre, usuario_id))
            registrar_auditoria(
                cursor, request, user, "EDITAR_NOMBRE",
                f"Cambió nombre de '{objetivo['username']}' de '{objetivo['nombre_completo']}' a '{nuevo_nombre}'",
            )
        conn.commit()
    finally:
        conn.close()

    if user["id"] == usuario_id:
        user["nombre_completo"] = nuevo_nombre
        request.session["user"] = user

    return RedirectResponse(url="/admin/usuarios?msg=Nombre+actualizado+correctamente", status_code=303)


@app.post("/admin/usuarios/{usuario_id}/username")
def editar_username_usuario(
    request: Request,
    usuario_id: int,
    username: str = Form(..., min_length=3, max_length=50),
):
    user = usuario_actual(request)
    if not user or user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    nuevo_username = username.strip()
    if " " in nuevo_username:
        return RedirectResponse(url="/admin/usuarios?error=El+usuario+no+puede+tener+espacios", status_code=303)

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT username FROM usuarios WHERE id = %s", (usuario_id,))
            objetivo = cursor.fetchone()
            if not objetivo:
                return RedirectResponse(url="/admin/usuarios?error=Usuario+no+encontrado", status_code=303)

            cursor.execute("UPDATE usuarios SET username = %s WHERE id = %s", (nuevo_username, usuario_id))
            registrar_auditoria(
                cursor, request, user, "EDITAR_USERNAME",
                f"Cambió nombre de usuario de '{objetivo['username']}' a '{nuevo_username}'",
            )
        conn.commit()
    except pymysql.err.IntegrityError:
        return RedirectResponse(url="/admin/usuarios?error=Ese+nombre+de+usuario+ya+existe", status_code=303)
    finally:
        conn.close()

    if user["id"] == usuario_id:
        user["username"] = nuevo_username
        request.session["user"] = user

    return RedirectResponse(url="/admin/usuarios?msg=Nombre+de+usuario+actualizado", status_code=303)


@app.post("/admin/usuarios/{usuario_id}/rol")
def cambiar_rol_usuario(request: Request, usuario_id: int, rol: str = Form(...)):
    user = usuario_actual(request)
    if not user or user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado.")
    if rol not in ("ADMIN", "VET"):
        return RedirectResponse(url="/admin/usuarios?error=Rol+inválido", status_code=303)

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE usuarios SET rol = %s WHERE id = %s AND rol != 'SUPERADMIN'",
                (rol, usuario_id),
            )
            registrar_auditoria(cursor, request, user, "CAMBIAR_ROL", f"Cambió rol del usuario #{usuario_id} a {rol}")
        conn.commit()
    finally:
        conn.close()

    return RedirectResponse(url="/admin/usuarios?msg=Rol+actualizado", status_code=303)


@app.post("/admin/usuarios/{usuario_id}/reset-password")
def resetear_password_usuario(request: Request, usuario_id: int):
    user = usuario_actual(request)
    if not user or user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    clave_temporal = f"vet-{secrets.token_hex(3)}"
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT username FROM usuarios WHERE id = %s AND rol != 'SUPERADMIN'", (usuario_id,))
            objetivo = cursor.fetchone()
            if not objetivo:
                return RedirectResponse(url="/admin/usuarios?error=No+se+puede+resetear+este+usuario", status_code=303)

            cursor.execute(
                "UPDATE usuarios SET password_hash = %s, debe_cambiar_password = 1 WHERE id = %s",
                (hash_password(clave_temporal), usuario_id),
            )
            registrar_auditoria(cursor, request, user, "RESET_PASSWORD", f"Reseteó contraseña de '{objetivo['username']}'")
        conn.commit()
    finally:
        conn.close()

    # La clave temporal viaja en la sesión (se muestra una sola vez) y no en la
    # URL: en la URL quedaría en el historial del navegador y en los logs.
    request.session["clave_temporal"] = {"usuario": objetivo["username"], "clave": clave_temporal}
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@app.get("/admin/respaldos", response_class=HTMLResponse)
def vista_respaldos(request: Request, msg: str = ""):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso exclusivo para SUPERADMIN.")

    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM config_respaldos WHERE id = 1")
            config = cursor.fetchone()
    finally:
        conn.close()

    archivos = []
    if os.path.isdir(BACKUP_DIR):
        for nombre in sorted(os.listdir(BACKUP_DIR), reverse=True):
            if nombre.endswith(".sql"):
                ruta = os.path.join(BACKUP_DIR, nombre)
                stat = os.stat(ruta)
                archivos.append({
                    "nombre": nombre,
                    "tamano": f"{stat.st_size / 1024:.1f} KB",
                    "fecha": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                })

    return templates.TemplateResponse(
        "admin_respaldos.html",
        {"request": request, "user": user, "config": config, "archivos": archivos, "msg": msg, "hoy": date.today().isoformat()},
    )


@app.get("/admin/respaldos/descargar-ahora")
def descargar_respaldo_ahora(request: Request):
    user = usuario_actual(request)
    if not user or user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    contenido = generar_sql_respaldo()
    nombre = f"respaldo_vetslan_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sql"
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            registrar_auditoria(cursor, request, user, "DESCARGAR_RESPALDO", f"Descargó respaldo manual: {nombre}")
        conn.commit()
    finally:
        conn.close()

    return Response(
        content=contenido,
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
):
    user = usuario_actual(request)
    if not user or user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    freq_valida = frecuencia if frecuencia in ("FECHA_UNICA", "DIARIO", "SEMANAL", "MENSUAL") else "DIARIO"
    fecha_val = fecha_programada if fecha_programada and fecha_programada.strip() else None
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE config_respaldos SET activo = %s, frecuencia = %s, fecha_programada = %s, hora_programada = %s WHERE id = 1",
                (1 if activo == 1 else 0, freq_valida, fecha_val, hora_programada[:5]),
            )
            registrar_auditoria(
                cursor, request, user, "CONFIG_RESPALDO",
                f"Programación de respaldo: {'ACTIVO' if activo == 1 else 'INACTIVO'} | {freq_valida} | Fecha: {fecha_val or '-'} | Hora: {hora_programada[:5]}",
            )
        conn.commit()
    finally:
        conn.close()
    return RedirectResponse(url="/admin/respaldos?msg=Programación+guardada+correctamente", status_code=303)


@app.get("/admin/respaldos/archivo/{nombre_archivo}")
def descargar_archivo_respaldo(request: Request, nombre_archivo: str):
    user = usuario_actual(request)
    if not user or user["rol"] != "SUPERADMIN":
        raise HTTPException(status_code=403, detail="Acceso denegado.")
    if "/" in nombre_archivo or "\\" in nombre_archivo or ".." in nombre_archivo or not nombre_archivo.endswith(".sql"):
        raise HTTPException(status_code=400, detail="Nombre de archivo inválido.")

    ruta = os.path.join(BACKUP_DIR, nombre_archivo)
    if not os.path.isfile(ruta):
        raise HTTPException(status_code=404, detail="Archivo no encontrado.")
    return FileResponse(path=ruta, filename=nombre_archivo, media_type="application/sql")
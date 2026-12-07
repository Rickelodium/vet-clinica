import os
from contextlib import asynccontextmanager
from datetime import date
from typing import Optional
import bcrypt
import pymysql
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
import secrets
from urllib.parse import quote_plus

PRECIO_SOCIO = 780
PRECIO_PAGO_UNICO = 2000


def obtener_conexion():
    return pymysql.connect(
        host=os.getenv("DB_HOST", "db"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verificar_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))


def inicializar_usuarios_por_defecto():
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("ALTER TABLE usuarios MODIFY COLUMN rol VARCHAR(20) NOT NULL")
            try:
                cursor.execute("ALTER TABLE usuarios ADD COLUMN debe_cambiar_password TINYINT(1) NOT NULL DEFAULT 0")
            except Exception:
                pass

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
        conn.commit()
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    inicializar_usuarios_por_defecto()
    yield


app = FastAPI(title="Sistema Veterinario", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=os.getenv("SECRET_KEY", "clave-temporal-cambiar-en-env"), session_cookie="vet_session", same_site="lax", https_only=False)
templates = Jinja2Templates(directory="app/templates")


@app.middleware("http")
async def agregar_cabeceras_seguridad(request: Request, call_next):
    response = await call_next(request)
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
    finally:
        conn.close()

    if not user or not verificar_password(password, user["password_hash"]):
        return templates.TemplateResponse("login.html", {"request": request, "error": "Usuario o contraseña incorrectos."}, status_code=401)

    request.session["user"] = {
        "id": user["id"],
        "username": user["username"],
        "nombre_completo": user["nombre_completo"],
        "rol": user["rol"],
        "debe_cambiar_password": bool(user.get("debe_cambiar_password", 0)),
    }
    if request.session["user"]["debe_cambiar_password"]:
        return RedirectResponse(url="/cambiar-password", status_code=303)
    if user["rol"] == "SUPERADMIN":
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
                        para_avisar.append({"id": item["id"], "mascota": item["nombre"], "dueno": item["dueno"], "telefono": item["telefono"], "tipo_cliente": item["tipo_cliente"], "dias_restantes": dias, "monto": tarifa})

                resumen_admin = {
                    "socios_vigentes": socios_vigentes, "socios_vencidos": socios_vencidos,
                    "unico_vigente": unico_vigente, "unico_vencido": unico_vencido,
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

    return templates.TemplateResponse("index.html", {"request": request, "user": user, "pacientes": pacientes, "resumen_admin": resumen_admin, "q": termino, "tipo": tipo_filtro, "hoy": date.today().isoformat()})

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
    finally:
        conn.close()
    return templates.TemplateResponse("paciente.html", {"request": request, "user": user, "paciente": paciente, "historias": historias, "ver_todo": ver_todo, "hoy": date.today().isoformat()})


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
):
    user = usuario_actual(request)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    if user["rol"] != "VET":
        raise HTTPException(status_code=403, detail="Acceso denegado: solo el personal veterinario puede registrar historias clínicas.")

    peso_valor = float(peso_kg) if peso_kg and peso_kg.strip() else None
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO historias_clinicas (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg, veterinario_nombre) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (paciente_id, fecha_consulta, motivo.strip(), diagnostico.strip(), tratamiento.strip(), peso_valor, user["nombre_completo"]),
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

    return templates.TemplateResponse(
        "admin_usuarios.html",
        {"request": request, "user": user, "usuarios": usuarios, "msg": msg, "error": error},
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
        conn.commit()
    except pymysql.err.IntegrityError:
        return RedirectResponse(url="/admin/usuarios?error=Ese+usuario+ya+existe", status_code=303)
    finally:
        conn.close()

    return RedirectResponse(url="/admin/usuarios?msg=Usuario+creado+correctamente", status_code=303)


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
        conn.commit()
    finally:
        conn.close()

    mensaje = f"Clave de {objetivo['username']} reseteada. Nueva clave temporal: {clave_temporal} (deberá cambiarla al ingresar)."
    return RedirectResponse(url=f"/admin/usuarios?msg={quote_plus(mensaje)}", status_code=303)
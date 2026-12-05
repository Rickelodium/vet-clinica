import os
from datetime import date
from typing import Optional
import pymysql
from fastapi import FastAPI, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

app = FastAPI(title="Sistema Veterinario")
templates = Jinja2Templates(directory="app/templates")


@app.middleware("http")
async def agregar_cabeceras_seguridad(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def obtener_conexion():
    return pymysql.connect(
        host=os.getenv("DB_HOST", "db"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )


@app.get("/", response_class=HTMLResponse)
def inicio(request: Request, q: str = ""):
    termino = q.strip()
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            if termino:
                like = f"%{termino}%"
                cursor.execute(
                    """
                    SELECT p.id, p.nombre, p.especie, p.raza,
                           pr.nombre_completo AS dueno, pr.telefono
                    FROM pacientes p
                    INNER JOIN propietarios pr ON p.propietario_id = pr.id
                    WHERE p.nombre LIKE %s
                       OR pr.nombre_completo LIKE %s
                       OR pr.telefono LIKE %s
                    ORDER BY p.nombre ASC
                    LIMIT 50
                    """,
                    (like, like, like),
                )
            else:
                cursor.execute(
                    """
                    SELECT p.id, p.nombre, p.especie, p.raza,
                           pr.nombre_completo AS dueno, pr.telefono
                    FROM pacientes p
                    INNER JOIN propietarios pr ON p.propietario_id = pr.id
                    ORDER BY p.id DESC
                    LIMIT 20
                    """
                )
            pacientes = cursor.fetchall()
    finally:
        conn.close()

    return templates.TemplateResponse(
        "index.html",
        {"request": request, "pacientes": pacientes, "q": termino},
    )


@app.post("/paciente/nuevo")
def crear_paciente(
    dueno_nombre: str = Form(..., min_length=2, max_length=120),
    dueno_telefono: str = Form(..., min_length=4, max_length=30),
    nombre: str = Form(..., min_length=1, max_length=80),
    especie: str = Form(..., min_length=2, max_length=50),
    raza: str = Form("Mestizo", max_length=80),
    alergias_notas: str = Form("", max_length=255),
):
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO propietarios (nombre_completo, telefono) VALUES (%s, %s)",
                (dueno_nombre.strip(), dueno_telefono.strip()),
            )
            propietario_id = cursor.lastrowid
            cursor.execute(
                """
                INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    propietario_id,
                    nombre.strip(),
                    especie.strip(),
                    raza.strip() or "Mestizo",
                    alergias_notas.strip(),
                ),
            )
            paciente_id = cursor.lastrowid
        conn.commit()
    finally:
        conn.close()

    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@app.get("/paciente/{paciente_id}", response_class=HTMLResponse)
def ver_paciente(request: Request, paciente_id: int, ver_todo: int = 0):
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT p.*, pr.nombre_completo AS dueno, pr.telefono
                FROM pacientes p
                INNER JOIN propietarios pr ON p.propietario_id = pr.id
                WHERE p.id = %s
                """,
                (paciente_id,),
            )
            paciente = cursor.fetchone()
            if not paciente:
                raise HTTPException(status_code=404, detail="Paciente no encontrado")

            if ver_todo == 1:
                cursor.execute(
                    """
                    SELECT * FROM historias_clinicas
                    WHERE paciente_id = %s
                    ORDER BY fecha_consulta DESC, id DESC
                    """,
                    (paciente_id,),
                )
            else:
                cursor.execute(
                    """
                    SELECT * FROM historias_clinicas
                    WHERE paciente_id = %s
                      AND fecha_consulta >= DATE_SUB(CURDATE(), INTERVAL 5 YEAR)
                    ORDER BY fecha_consulta DESC, id DESC
                    """,
                    (paciente_id,),
                )
            historias = cursor.fetchall()
    finally:
        conn.close()

    return templates.TemplateResponse(
        "paciente.html",
        {
            "request": request,
            "paciente": paciente,
            "historias": historias,
            "ver_todo": ver_todo,
            "hoy": date.today().isoformat(),
        },
    )


@app.post("/paciente/{paciente_id}/historia")
def agregar_historia(
    paciente_id: int,
    fecha_consulta: date = Form(...),
    motivo: str = Form(..., min_length=2, max_length=200),
    diagnostico: str = Form(..., min_length=2),
    tratamiento: str = Form(..., min_length=2),
    peso_kg: Optional[str] = Form(None),
):
    peso_valor = float(peso_kg) if peso_kg and peso_kg.strip() else None
    conn = obtener_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO historias_clinicas
                (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    paciente_id,
                    fecha_consulta,
                    motivo.strip(),
                    diagnostico.strip(),
                    tratamiento.strip(),
                    peso_valor,
                ),
            )
        conn.commit()
    finally:
        conn.close()

    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)
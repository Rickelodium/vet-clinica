"""Panel exclusivo de SUPERADMIN: usuarios, auditoría, tarifas dinámicas y respaldos BD."""

from __future__ import annotations

import asyncio
import os
import secrets
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

import pymysql
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, StreamingResponse

from app.config import (
    BACKUP_DIR,
    BOVEDA_MIN_PASSWORD_LEN,
    HORA_RE,
    MAX_RESTORE_BYTES,
    USERNAME_RE,
    logger,
)
from app.db import obtener_conexion
from app.security import (
    exigir_sesion_accion,
    exigir_sesion_get,
    hash_password,
    limpiar_intentos_usuario,
    login_esta_bloqueado,
    obtener_ip,
    pop_flash,
    registrar_auditoria,
    registrar_intento_fallido,
    render_template,
    set_flash,
    verificar_csrf,
    verificar_password,
)
from app.services.boveda import (
    BovedaClaveInvalidaError,
    BovedaError,
    activar_boveda_sync,
    boveda_esta_abierta,
    cambiar_clave_boveda_sync,
    desactivar_boveda_sync,
    desbloquear_boveda_sync,
    descifrar_campo,
    es_respaldo_cifrado,
    obtener_estado_boveda,
    sellar_boveda_sync,
)
from app.services.planes import formatear_uyu_entero, parsear_monto_decimal
from app.services.respaldos import (
    generar_respaldo_cifrado_bytes_sync,
    generar_sql_respaldo_chunks,
    guardar_respaldo_cifrado_sync,
    restaurar_base_datos_sync,
    restaurar_respaldo_cifrado_sync,
)
from app.services.tarifas import guardar_tarifas, invalidar_cache_tarifas, obtener_tarifas

router = APIRouter(prefix="/admin")


@router.get("/usuarios", response_class=HTMLResponse)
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
        {
            "user": user,
            "usuarios": usuarios,
            "boveda": obtener_estado_boveda(),
            "msg": msg,
            "error": error,
        },
    )


@router.get("/auditoria", response_class=HTMLResponse)
def panel_auditoria(request: Request, accion: str = "", q: str = ""):
    user, redir = exigir_sesion_get(request, roles_permitidos=("SUPERADMIN",))
    if redir:
        return redir

    boveda = obtener_estado_boveda()
    q_limpia = q.strip()
    accion_limpia = accion.strip()
    condiciones, params = [], []
    if accion_limpia:
        condiciones.append("accion = %s")
        params.append(accion_limpia)

    filtrar_q_en_python = bool(q_limpia and boveda["activa"])
    if q_limpia and not filtrar_q_en_python:
        like = f"%{q_limpia}%"
        condiciones.append("(usuario LIKE %s OR detalle LIKE %s OR ip_origen LIKE %s OR equipo LIKE %s)")
        params.extend([like, like, like, like])
    where_sql = f"WHERE {' AND '.join(condiciones)}" if condiciones else ""
    limite = 1000 if filtrar_q_en_python else 250

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                f"SELECT * FROM auditoria_logs {where_sql} ORDER BY id DESC LIMIT {limite}",
                tuple(params),
            )
            logs_raw = cursor.fetchall()
            cursor.execute("SELECT DISTINCT accion FROM auditoria_logs ORDER BY accion ASC")
            acciones = [r["accion"] for r in cursor.fetchall()]

    fallback = "🔒 [Detalle cifrado — desbloquea la Bóveda de Cifrado Alto para leer]"
    logs = []
    q_low = q_limpia.lower()
    for log in logs_raw:
        log["detalle"] = descifrar_campo(log.get("detalle"), fallback_sellada=fallback)
        if filtrar_q_en_python:
            haystack = " ".join(
                str(log.get(k) or "") for k in ("usuario", "detalle", "ip_origen", "equipo")
            ).lower()
            if q_low not in haystack:
                continue
        logs.append(log)
        if len(logs) >= 250:
            break

    return render_template(
        request,
        "admin_auditoria.html",
        {
            "user": user,
            "logs": logs,
            "acciones": acciones,
            "accion_sel": accion_limpia,
            "q": q_limpia,
            "boveda": boveda,
        },
    )


@router.get("/tarifas", response_class=HTMLResponse)
def vista_tarifas(request: Request):
    user, redir = exigir_sesion_get(request, roles_permitidos=("SUPERADMIN",))
    if redir:
        return redir

    msg, error = pop_flash(request)
    tarifas = obtener_tarifas(forzar_recarga=True)
    return render_template(
        request,
        "admin_tarifas.html",
        {"user": user, "tarifas": tarifas, "msg": msg, "error": error},
    )


@router.post("/tarifas")
def actualizar_tarifas(
    request: Request,
    precio_pago_unico: str = Form(...),
    precio_matricula: str = Form(...),
    precio_socio_mensual: str = Form(...),
    descuento_socio_anual_pct: int = Form(..., ge=0, le=90),
    descuento_socio_tienda_pct: int = Form(..., ge=0, le=90),
    descuento_anual_cirugia_pct: int = Form(..., ge=0, le=90),
    descuento_anual_urgencia_pct: int = Form(..., ge=0, le=90),
    dias_cobertura_mensual: int = Form(..., ge=15, le=60),
    dias_cobertura_anual: int = Form(..., ge=300, le=400),
    dias_tolerancia_anual: int = Form(..., ge=0, le=60),
    dias_baja_impago: int = Form(..., ge=31, le=365),
    dias_carencia_socio: int = Form(..., ge=0, le=180),
    permanencia_minima_meses: int = Form(..., ge=0, le=36),
    dia_tolerancia_mes_siguiente: int = Form(..., ge=1, le=28),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    try:
        valores = {
            "precio_pago_unico": parsear_monto_decimal(
                precio_pago_unico, minimo=Decimal("1.00"), nombre_campo="Consulta Particular"
            ),
            "precio_matricula": parsear_monto_decimal(
                precio_matricula, minimo=Decimal("0.00"), nombre_campo="Matrícula"
            ),
            "precio_socio_mensual": parsear_monto_decimal(
                precio_socio_mensual, minimo=Decimal("1.00"), nombre_campo="Cuota Socio Mensual"
            ),
            "descuento_socio_anual_pct": descuento_socio_anual_pct,
            "descuento_socio_tienda_pct": descuento_socio_tienda_pct,
            "descuento_anual_cirugia_pct": descuento_anual_cirugia_pct,
            "descuento_anual_urgencia_pct": descuento_anual_urgencia_pct,
            "dias_cobertura_mensual": dias_cobertura_mensual,
            "dias_cobertura_anual": dias_cobertura_anual,
            "dias_tolerancia_anual": dias_tolerancia_anual,
            "dias_baja_impago": dias_baja_impago,
            "dias_carencia_socio": dias_carencia_socio,
            "permanencia_minima_meses": permanencia_minima_meses,
            "dia_tolerancia_mes_siguiente": dia_tolerancia_mes_siguiente,
        }
    except HTTPException as exc:
        set_flash(request, "error", str(exc.detail))
        return RedirectResponse(url="/admin/tarifas", status_code=303)

    if dias_baja_impago <= dias_cobertura_mensual:
        set_flash(
            request,
            "error",
            "Los días para baja automática deben ser mayores que los días de cobertura mensual.",
        )
        return RedirectResponse(url="/admin/tarifas", status_code=303)

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            norm = guardar_tarifas(cursor, valores, user["nombre_completo"])
            registrar_auditoria(
                cursor,
                request,
                user,
                "ACTUALIZAR_TARIFAS",
                f"Actualizó tarifas: Particular ${formatear_uyu_entero(norm['precio_pago_unico'])}, "
                f"Mensual ${formatear_uyu_entero(norm['precio_socio_mensual'])}, "
                f"Anual Contado ${formatear_uyu_entero(norm['precio_socio_anual_contado'])} "
                f"({norm['descuento_socio_anual_pct']}% OFF), "
                f"Tienda {norm['descuento_socio_tienda_pct']}%, Cirugía {norm['descuento_anual_cirugia_pct']}%, "
                f"Urgencia {norm['descuento_anual_urgencia_pct']}%, Baja {norm['dias_baja_impago']}d, "
                f"Carencia {norm['dias_carencia_socio']}d",
            )
        conn.commit()

    invalidar_cache_tarifas()
    set_flash(
        request,
        "msg",
        f"Tarifas y bonificaciones actualizadas correctamente (Socio Anual Contado: "
        f"${formatear_uyu_entero(norm['precio_socio_anual_contado'])}/año).",
    )
    return RedirectResponse(url="/admin/tarifas", status_code=303)


@router.post("/usuarios/nuevo")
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
        set_flash(
            request,
            "error",
            "El nombre de usuario solo puede tener letras, números, punto, guion o guion bajo (3 a 50 caracteres).",
        )
        return RedirectResponse(url="/admin/usuarios", status_code=303)
    if rol not in ("ADMIN", "VET"):
        set_flash(request, "error", "Rol inválido.")
        return RedirectResponse(url="/admin/usuarios", status_code=303)

    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO usuarios (username, password_hash, nombre_completo, rol, activo, debe_cambiar_password)
                       VALUES (%s, %s, %s, %s, 1, 1)""",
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

    set_flash(
        request,
        "msg",
        f"Usuario '{username_limpio}' creado correctamente. Deberá cambiar su clave en el primer ingreso.",
    )
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@router.post("/usuarios/{usuario_id}/nombre")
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


@router.post("/usuarios/{usuario_id}/username")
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


@router.post("/usuarios/{usuario_id}/rol")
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


@router.post("/usuarios/{usuario_id}/estado")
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

    set_flash(
        request,
        "msg",
        f"Usuario '{objetivo['username']}' {'activado' if nuevo_estado else 'desactivado'} correctamente.",
    )
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@router.post("/usuarios/{usuario_id}/reset-password")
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

    set_flash(
        request,
        "msg",
        f"Clave de {objetivo['username']} reseteada. Nueva clave temporal: {clave_temporal} (deberá cambiarla al ingresar).",
    )
    return RedirectResponse(url="/admin/usuarios", status_code=303)


@router.get("/respaldos", response_class=HTMLResponse)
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
            if nombre.endswith(".sql") or nombre.endswith(".vetenc"):
                ruta = os.path.join(BACKUP_DIR, nombre)
                try:
                    stat = os.stat(ruta)
                    archivos.append(
                        {
                            "nombre": nombre,
                            "cifrado": nombre.endswith(".vetenc"),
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
            "boveda": obtener_estado_boveda(),
            "min_pass_len": BOVEDA_MIN_PASSWORD_LEN,
            "msg": msg,
            "error": error,
            "hoy": date.today().isoformat(),
        },
    )


@router.post("/respaldos/descargar-ahora")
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


@router.post("/respaldos/descargar-cifrado")
async def descargar_respaldo_cifrado(
    request: Request,
    clave_respaldo: str = Form(...),
    confirmar_clave_respaldo: str = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    if clave_respaldo != confirmar_clave_respaldo:
        set_flash(request, "error", "Las contraseñas del respaldo cifrado no coinciden.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    try:
        datos = await asyncio.to_thread(generar_respaldo_cifrado_bytes_sync, clave_respaldo)
    except ValueError as exc:
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/respaldos", status_code=303)
    except Exception as exc:
        logger.exception("Error generando respaldo cifrado .vetenc")
        set_flash(request, "error", f"No se pudo generar el respaldo cifrado ({exc}).")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    nombre = f"respaldo_vetslan_{datetime.now().strftime('%Y%m%d_%H%M%S')}.vetenc"
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            registrar_auditoria(
                cursor,
                request,
                user,
                "DESCARGAR_RESPALDO_CIFRADO",
                f"Descargó respaldo cifrado AES-256-GCM (.vetenc): {nombre}",
            )
        conn.commit()

    return Response(
        content=datos,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{nombre}"'},
    )


@router.post("/respaldos/guardar-cifrado")
async def guardar_respaldo_cifrado_servidor(
    request: Request,
    clave_respaldo: str = Form(...),
    confirmar_clave_respaldo: str = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    if clave_respaldo != confirmar_clave_respaldo:
        set_flash(request, "error", "Las contraseñas del respaldo cifrado no coinciden.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    try:
        nombre = await asyncio.to_thread(guardar_respaldo_cifrado_sync, clave_respaldo)
    except ValueError as exc:
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/respaldos", status_code=303)
    except Exception as exc:
        logger.exception("Error guardando respaldo cifrado en servidor")
        set_flash(request, "error", f"No se pudo guardar el respaldo cifrado ({exc}).")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            registrar_auditoria(
                cursor,
                request,
                user,
                "GUARDAR_RESPALDO_CIFRADO",
                f"Guardó respaldo cifrado AES-256-GCM en servidor: {nombre}",
            )
        conn.commit()

    set_flash(
        request,
        "msg",
        f"Respaldo cifrado AES-256-GCM guardado en el servidor: {nombre}. Recuerda resguardar la contraseña elegida.",
    )
    return RedirectResponse(url="/admin/respaldos", status_code=303)


@router.post("/respaldos/programar")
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
                f"Programación de respaldo: {'ACTIVO' if activo == 1 else 'INACTIVO'} | "
                f"{freq_valida} | Fecha: {fecha_val or '-'} | Hora: {hora_limpia}",
            )
        conn.commit()
    set_flash(request, "msg", "Programación guardada correctamente.")
    return RedirectResponse(url="/admin/respaldos", status_code=303)


@router.get("/respaldos/archivo/{nombre_archivo}")
def descargar_archivo_respaldo(request: Request, nombre_archivo: str):
    user, redir = exigir_sesion_get(request, roles_permitidos=("SUPERADMIN",))
    if redir:
        return redir

    if (
        "/" in nombre_archivo
        or "\\" in nombre_archivo
        or ".." in nombre_archivo
        or not (nombre_archivo.endswith(".sql") or nombre_archivo.endswith(".vetenc"))
    ):
        raise HTTPException(status_code=400, detail="Nombre de archivo inválido.")

    ruta = os.path.realpath(os.path.join(BACKUP_DIR, nombre_archivo))
    base = os.path.realpath(BACKUP_DIR)
    if not ruta.startswith(base + os.sep) or not os.path.isfile(ruta):
        raise HTTPException(status_code=404, detail="Archivo no encontrado.")

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            registrar_auditoria(cursor, request, user, "DESCARGAR_RESPALDO_ARCHIVO", f"Descargó respaldo almacenado: {nombre_archivo}")
        conn.commit()

    media_type = "application/octet-stream" if nombre_archivo.endswith(".vetenc") else "application/sql"
    return FileResponse(path=ruta, filename=nombre_archivo, media_type=media_type)


def _verificar_password_superadmin(usuario_id: int, password_confirm: str) -> bool:
    if not password_confirm:
        return False
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT password_hash FROM usuarios WHERE id = %s AND rol = 'SUPERADMIN' AND activo = 1 LIMIT 1",
                (usuario_id,),
            )
            fila = cursor.fetchone()
    return bool(fila and verificar_password(password_confirm, fila["password_hash"]))


def _finalizar_restauracion_respuesta(
    request: Request,
    user: dict,
    origen_txt: str,
    ejecutadas: int,
    respaldo_previo: str,
) -> RedirectResponse:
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


@router.post("/respaldos/restaurar")
async def restaurar_respaldo_upload(
    request: Request,
    archivo_sql: UploadFile = File(...),
    password_confirm: str = Form(...),
    password_respaldo: str = Form(""),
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
    es_ext_enc = nombre_archivo.lower().endswith(".vetenc")
    es_ext_sql = nombre_archivo.lower().endswith(".sql")
    if not (es_ext_sql or es_ext_enc):
        set_flash(request, "error", "El archivo debe tener extensión .sql o .vetenc.")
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
        if es_ext_enc or es_respaldo_cifrado(raw_bytes):
            if not password_respaldo:
                set_flash(request, "error", "Este respaldo está cifrado (.vetenc). Ingresa la contraseña del respaldo.")
                return RedirectResponse(url="/admin/respaldos", status_code=303)
            ejecutadas, respaldo_previo = await asyncio.to_thread(
                restaurar_respaldo_cifrado_sync, raw_bytes, password_respaldo
            )
        else:
            try:
                contenido_sql = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                set_flash(request, "error", "El archivo .sql no tiene codificación UTF-8 válida.")
                return RedirectResponse(url="/admin/respaldos", status_code=303)
            ejecutadas, respaldo_previo = await asyncio.to_thread(restaurar_base_datos_sync, contenido_sql)
    except ValueError as exc:
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/respaldos", status_code=303)
    except Exception as exc:
        logger.exception("Error restaurando base de datos desde archivo subido")
        set_flash(request, "error", f"No se pudo completar la restauración ({exc}).")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    nombre_seguro = os.path.basename(nombre_archivo)[:120]
    return _finalizar_restauracion_respuesta(request, user, f"archivo subido '{nombre_seguro}'", ejecutadas, respaldo_previo)


@router.post("/respaldos/restaurar-servidor/{nombre_archivo}")
async def restaurar_respaldo_servidor(
    request: Request,
    nombre_archivo: str,
    password_confirm: str = Form(...),
    password_respaldo: str = Form(""),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    if not _verificar_password_superadmin(user["id"], password_confirm):
        set_flash(request, "error", "Contraseña de SUPERADMIN incorrecta. Restauración cancelada.")
        return RedirectResponse(url="/admin/respaldos", status_code=303)

    es_ext_enc = nombre_archivo.endswith(".vetenc")
    es_ext_sql = nombre_archivo.endswith(".sql")
    if "/" in nombre_archivo or "\\" in nombre_archivo or ".." in nombre_archivo or not (es_ext_sql or es_ext_enc):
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
        if es_ext_enc:
            if not password_respaldo:
                set_flash(request, "error", "Debes ingresar la contraseña del archivo cifrado .vetenc.")
                return RedirectResponse(url="/admin/respaldos", status_code=303)
            with open(ruta, "rb") as f:
                raw_bytes = f.read()
            ejecutadas, respaldo_previo = await asyncio.to_thread(
                restaurar_respaldo_cifrado_sync, raw_bytes, password_respaldo
            )
        else:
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


# =====================================================================
# BÓVEDA DE CIFRADO ALTO (AES-256-GCM + SCRYPT)
# =====================================================================

@router.get("/boveda", response_class=HTMLResponse)
def vista_boveda(request: Request):
    user, redir = exigir_sesion_get(request, roles_permitidos=("SUPERADMIN",))
    if redir:
        return redir

    msg, error = pop_flash(request)
    boveda = obtener_estado_boveda(forzar_recarga=True)
    return render_template(
        request,
        "admin_boveda.html",
        {
            "user": user,
            "boveda": boveda,
            "min_pass_len": BOVEDA_MIN_PASSWORD_LEN,
            "msg": msg,
            "error": error,
        },
    )


@router.post("/boveda/activar", response_class=HTMLResponse)
async def activar_boveda(
    request: Request,
    password_superadmin: str = Form(...),
    clave_maestra: str = Form(...),
    confirmar_clave: str = Form(...),
    sellar_inmediatamente: int = Form(0),
    crear_respaldo_cifrado: int = Form(0),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    if not _verificar_password_superadmin(user["id"], password_superadmin):
        set_flash(request, "error", "Contraseña actual de SUPERADMIN incorrecta.")
        return RedirectResponse(url="/admin/boveda", status_code=303)

    if clave_maestra != confirmar_clave:
        set_flash(request, "error", "La contraseña de cifrado alto y su confirmación no coinciden.")
        return RedirectResponse(url="/admin/boveda", status_code=303)

    try:
        res = await asyncio.to_thread(
            activar_boveda_sync,
            clave_maestra,
            user["nombre_completo"],
            bool(sellar_inmediatamente == 1),
            bool(crear_respaldo_cifrado == 1),
        )
    except (ValueError, BovedaError) as exc:
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/boveda", status_code=303)
    except Exception as exc:
        logger.exception("Error activando Bóveda de Cifrado Alto")
        set_flash(request, "error", f"No se pudo activar el cifrado alto ({exc}).")
        return RedirectResponse(url="/admin/boveda", status_code=303)

    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                estado_txt = "SELLADA (cerrada)" if res["sellada"] else "ABIERTA (clave en RAM)"
                extra_bk = f" Respaldo cifrado previo: {res['respaldo_archivo']}." if res["respaldo_archivo"] else ""
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "BOVEDA_ACTIVAR",
                    f"Activó Cifrado Alto AES-256-GCM+scrypt sobre {res['registros_cifrados']} registros. "
                    f"Estado inicial: {estado_txt}.{extra_bk}",
                )
            conn.commit()
    except Exception:
        logger.exception("No se pudo auditar BOVEDA_ACTIVAR")

    # Renderiza una única vez la página imprimible con el Código de Recuperación (nunca guardado en disco ni cookie)
    return render_template(
        request,
        "admin_boveda_recovery.html",
        {
            "user": user,
            "titulo_operacion": "Cifrado Alto Activado Correctamente",
            "recovery_code": res["recovery_code"],
            "registros_cifrados": res["registros_cifrados"],
            "sellada": res["sellada"],
            "respaldo_archivo": res["respaldo_archivo"],
        },
    )


@router.post("/boveda/sellar")
async def sellar_boveda(
    request: Request,
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    try:
        await asyncio.to_thread(sellar_boveda_sync)
    except BovedaError as exc:
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/boveda", status_code=303)

    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "BOVEDA_SELLAR",
                    "Cerró (selló) la Bóveda de Cifrado Alto: clave borrada de RAM y acceso clínico/caja bloqueado.",
                )
            conn.commit()
    except Exception:
        logger.exception("No se pudo auditar BOVEDA_SELLAR")

    set_flash(
        request,
        "msg",
        "🔒 Base de datos CERRADA (sellada). La clave fue borrada de la memoria RAM y ningún usuario Administrativo o Veterinario podrá operar hasta que la desbloquees.",
    )
    return RedirectResponse(url="/admin/boveda", status_code=303)


@router.post("/boveda/desbloquear")
async def desbloquear_boveda(
    request: Request,
    secreto_boveda: str = Form(...),
    modo_desbloqueo: str = Form("password"),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))
    ip = obtener_ip(request)
    if login_esta_bloqueado(ip, "__boveda__"):
        set_flash(request, "error", "Demasiados intentos fallidos de desbloqueo. Espera 5 minutos antes de reintentar.")
        return RedirectResponse(url="/admin/boveda", status_code=303)

    usar_recovery = modo_desbloqueo == "recovery"
    try:
        await asyncio.to_thread(desbloquear_boveda_sync, secreto_boveda, usar_recovery)
    except (BovedaClaveInvalidaError, BovedaError) as exc:
        registrar_intento_fallido(ip, "__boveda__")
        try:
            with obtener_conexion() as conn:
                with conn.cursor() as cursor:
                    registrar_auditoria(
                        cursor,
                        request,
                        user,
                        "BOVEDA_DESBLOQUEAR_FALLO",
                        f"Intento fallido al desbloquear Bóveda ({'Código de Recuperación' if usar_recovery else 'Contraseña Maestra'}).",
                    )
                conn.commit()
        except Exception:
            logger.exception("No se pudo auditar fallo de desbloqueo")
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/boveda", status_code=303)

    limpiar_intentos_usuario(ip, "__boveda__")
    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "BOVEDA_DESBLOQUEAR",
                    f"Desbloqueó (abrió) la Bóveda de Cifrado Alto mediante {'Código de Recuperación' if usar_recovery else 'Contraseña Maestra'}.",
                )
            conn.commit()
    except Exception:
        logger.exception("No se pudo auditar BOVEDA_DESBLOQUEAR")

    if usar_recovery:
        set_flash(
            request,
            "msg",
            "🔓 Bóveda desbloqueada usando el Código de Recuperación. Se recomienda establecer una nueva Contraseña Maestra ahora en la sección 'Cambiar Contraseña de Cifrado'.",
        )
    else:
        set_flash(
            request,
            "msg",
            "🔓 Base de datos ABIERTA y operativa (clave cargada únicamente en RAM). Recepción y Veterinarios ya pueden trabajar.",
        )
    return RedirectResponse(url="/admin/boveda", status_code=303)


@router.post("/boveda/cambiar-clave", response_class=HTMLResponse)
async def cambiar_clave_boveda(
    request: Request,
    password_superadmin: str = Form(...),
    secreto_actual: str = Form(...),
    modo_actual: str = Form("password"),
    nueva_clave: str = Form(...),
    confirmar_nueva_clave: str = Form(...),
    rotar_recovery: int = Form(0),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    if not _verificar_password_superadmin(user["id"], password_superadmin):
        set_flash(request, "error", "Contraseña actual de SUPERADMIN incorrecta.")
        return RedirectResponse(url="/admin/boveda", status_code=303)

    if nueva_clave != confirmar_nueva_clave:
        set_flash(request, "error", "La nueva contraseña de cifrado y su confirmación no coinciden.")
        return RedirectResponse(url="/admin/boveda", status_code=303)

    usar_recovery = modo_actual == "recovery"
    quiere_rotar_rec = rotar_recovery == 1
    try:
        nuevo_recovery = await asyncio.to_thread(
            cambiar_clave_boveda_sync,
            secreto_actual,
            nueva_clave,
            usar_recovery,
            quiere_rotar_rec,
        )
    except (ValueError, BovedaClaveInvalidaError, BovedaError) as exc:
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/boveda", status_code=303)

    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "BOVEDA_CAMBIAR_CLAVE",
                    f"Cambió la contraseña maestra de la Bóveda (verificada con {'Código de Recuperación' if usar_recovery else 'Clave actual'}"
                    f"{', rotó Código de Recuperación' if quiere_rotar_rec else ''}).",
                )
            conn.commit()
    except Exception:
        logger.exception("No se pudo auditar BOVEDA_CAMBIAR_CLAVE")

    if nuevo_recovery:
        return render_template(
            request,
            "admin_boveda_recovery.html",
            {
                "user": user,
                "titulo_operacion": "Contraseña Maestra y Código de Recuperación Actualizados",
                "recovery_code": nuevo_recovery,
                "registros_cifrados": None,
                "sellada": not boveda_esta_abierta(),
                "respaldo_archivo": None,
            },
        )

    set_flash(request, "msg", "Contraseña maestra de la Bóveda actualizada correctamente (rotación instantánea de clave).")
    return RedirectResponse(url="/admin/boveda", status_code=303)


@router.post("/boveda/desactivar")
async def desactivar_boveda(
    request: Request,
    password_superadmin: str = Form(...),
    secreto_boveda: str = Form(...),
    modo_desactivar: str = Form("password"),
    confirmar_desactivar: str = Form(""),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("SUPERADMIN",))

    if confirmar_desactivar != "1":
        set_flash(request, "error", "Debes marcar la casilla de confirmación para descifrar toda la base de datos.")
        return RedirectResponse(url="/admin/boveda", status_code=303)

    if not _verificar_password_superadmin(user["id"], password_superadmin):
        set_flash(request, "error", "Contraseña actual de SUPERADMIN incorrecta.")
        return RedirectResponse(url="/admin/boveda", status_code=303)

    usar_recovery = modo_desactivar == "recovery"
    try:
        descifrados = await asyncio.to_thread(desactivar_boveda_sync, secreto_boveda, usar_recovery)
    except (BovedaClaveInvalidaError, BovedaError) as exc:
        set_flash(request, "error", str(exc))
        return RedirectResponse(url="/admin/boveda", status_code=303)
    except Exception as exc:
        logger.exception("Error desactivando Bóveda de Cifrado Alto")
        set_flash(request, "error", f"No se pudo desactivar el cifrado ({exc}).")
        return RedirectResponse(url="/admin/boveda", status_code=303)

    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "BOVEDA_DESACTIVAR",
                    f"Desactivó el Cifrado Alto y descifró {descifrados} registros en MariaDB.",
                )
            conn.commit()
    except Exception:
        logger.exception("No se pudo auditar BOVEDA_DESACTIVAR")

    set_flash(
        request,
        "msg",
        f"Cifrado Alto desactivado correctamente ({descifrados} registros restaurados a texto plano en MariaDB).",
    )
    return RedirectResponse(url="/admin/boveda", status_code=303)

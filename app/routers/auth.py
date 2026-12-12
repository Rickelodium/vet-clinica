"""Rutas de autenticación y gestión de contraseña propia."""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import logger
from app.db import obtener_conexion
from app.security import (
    hash_password,
    limpiar_intentos_usuario,
    login_esta_bloqueado,
    obtener_ip,
    pop_flash,
    registrar_auditoria,
    registrar_auditoria_anonima,
    registrar_intento_fallido,
    render_template,
    set_flash,
    usuario_actual,
    verificar_csrf,
    verificar_password,
)

router = APIRouter()


@router.get("/login", response_class=HTMLResponse)
def vista_login(request: Request):
    user = usuario_actual(request)
    if user:
        if user.get("debe_cambiar_password"):
            return RedirectResponse(url="/cambiar-password", status_code=303)
        destino = "/admin/usuarios" if user["rol"] == "SUPERADMIN" else "/"
        return RedirectResponse(url=destino, status_code=303)
    _, error = pop_flash(request)
    return render_template(request, "login.html", {"error": error})


@router.post("/login")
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
    request.session.clear()
    request.session["user"] = user_dict
    request.session["csrf_token"] = secrets.token_urlsafe(32)

    if user_dict["debe_cambiar_password"]:
        return RedirectResponse(url="/cambiar-password", status_code=303)
    if user_dict["rol"] == "SUPERADMIN":
        return RedirectResponse(url="/admin/usuarios", status_code=303)
    return RedirectResponse(url="/", status_code=303)


@router.post("/logout")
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


@router.get("/cambiar-password", response_class=HTMLResponse)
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


@router.post("/cambiar-password")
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

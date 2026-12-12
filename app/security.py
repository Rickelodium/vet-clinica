"""Autenticación, CSRF, auditoría, rate limiting persistente en BD y renderizado de plantillas."""

from __future__ import annotations

import hmac
import secrets
from datetime import datetime, timedelta
from typing import Optional

import bcrypt
from fastapi import Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.config import (
    APP_VERSION,
    ASSET_VERSION,
    BASE_DIR,
    EQUIPO_RE,
    LOGIN_MAX_INTENTOS_IP,
    LOGIN_MAX_INTENTOS_USUARIO,
    LOGIN_VENTANA_SEGUNDOS,
    logger,
)
from app.db import obtener_conexion
from app.services.boveda import boveda_esta_sellada, cifrar_campo_si_abierta, obtener_estado_boveda
from app.services.planes import formatear_uyu_decimal, formatear_uyu_entero

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.filters["uyu"] = formatear_uyu_entero
templates.env.filters["uyu_dec"] = formatear_uyu_decimal


def render_template(
    request: Request,
    template_name: str,
    context: dict,
    status_code: int = 200,
) -> HTMLResponse:
    ctx = {
        "request": request,
        "csrf_token": obtener_csrf_token(request),
        "asset_v": ASSET_VERSION,
        "app_version": APP_VERSION,
        **context,
    }
    return templates.TemplateResponse(request=request, name=template_name, context=ctx, status_code=status_code)


def obtener_ip(request: Request) -> str:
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
    detalle_guardado = cifrar_campo_si_abierta(detalle)
    cursor.execute(
        """INSERT INTO auditoria_logs (usuario, rol, accion, detalle, ip_origen, equipo)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (
            f"{user['nombre_completo']} ({user['username']})"[:150],
            user["rol"][:20],
            accion[:60],
            detalle_guardado,
            obtener_ip(request),
            obtener_equipo(request),
        ),
    )


def registrar_auditoria_anonima(
    cursor,
    request: Request,
    usuario_txt: str,
    rol: str,
    accion: str,
    detalle: str,
) -> None:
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


# Rate limiting persistente en BD (compatible con múltiples workers de Uvicorn)
def login_esta_bloqueado(ip: str, username: str) -> bool:
    limite = datetime.now() - timedelta(seconds=LOGIN_VENTANA_SEGUNDOS)
    user_low = username.lower()[:50]
    ip_limpia = ip[:45]
    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("DELETE FROM login_intentos WHERE creado_en < %s", (limite,))
                cursor.execute(
                    """SELECT COUNT(*) AS total FROM login_intentos
                       WHERE ip_origen = %s AND username = %s AND creado_en >= %s""",
                    (ip_limpia, user_low, limite),
                )
                cnt_user = int(cursor.fetchone()["total"])
                cursor.execute(
                    """SELECT COUNT(*) AS total FROM login_intentos
                       WHERE ip_origen = %s AND creado_en >= %s""",
                    (ip_limpia, limite),
                )
                cnt_ip = int(cursor.fetchone()["total"])
            conn.commit()
        return cnt_user >= LOGIN_MAX_INTENTOS_USUARIO or cnt_ip >= LOGIN_MAX_INTENTOS_IP
    except Exception:
        logger.exception("Error consultando tabla login_intentos; permitiendo intento")
        return False


def registrar_intento_fallido(ip: str, username: str) -> None:
    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO login_intentos (ip_origen, username, creado_en) VALUES (%s, %s, NOW())",
                    (ip[:45], username.lower()[:50]),
                )
            conn.commit()
    except Exception:
        logger.exception("Error registrando intento fallido en login_intentos")


def limpiar_intentos_usuario(ip: str, username: str) -> None:
    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM login_intentos WHERE ip_origen = %s AND username = %s",
                    (ip[:45], username.lower()[:50]),
                )
            conn.commit()
    except Exception:
        logger.exception("Error limpiando intentos de login")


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


def exigir_sesion_get(
    request: Request,
    roles_permitidos: Optional[tuple[str, ...]] = None,
) -> tuple[Optional[dict], Optional[HTMLResponse | RedirectResponse]]:
    user = usuario_actual(request)
    if not user:
        return None, RedirectResponse(url="/login", status_code=303)
    if user.get("debe_cambiar_password"):
        return None, RedirectResponse(url="/cambiar-password", status_code=303)
    if roles_permitidos and user["rol"] not in roles_permitidos:
        raise HTTPException(status_code=403, detail="Acceso denegado para tu perfil.")
    if user["rol"] != "SUPERADMIN" and boveda_esta_sellada():
        return None, render_template(
            request,
            "boveda_sellada.html",
            {"user": user, "boveda": obtener_estado_boveda()},
            status_code=503,
        )
    return user, None


def exigir_sesion_accion(request: Request, roles_permitidos: tuple[str, ...]) -> dict:
    user = usuario_actual(request)
    if not user:
        raise HTTPException(status_code=401, detail="Sesión expirada. Inicia sesión nuevamente.")
    if user.get("debe_cambiar_password"):
        raise HTTPException(status_code=403, detail="Debes cambiar tu contraseña antes de realizar esta acción.")
    if user["rol"] not in roles_permitidos:
        raise HTTPException(status_code=403, detail="Acceso denegado para tu perfil.")
    if user["rol"] != "SUPERADMIN" and boveda_esta_sellada():
        raise HTTPException(
            status_code=503,
            detail="Base de datos cerrada con Cifrado Alto. Solicita al Administrador del Sistema que la desbloquee.",
        )
    return user

"""Punto de entrada principal de VetsLAN (arquitectura modular v1.5.2 con Bóveda de Cifrado Alto)."""

from __future__ import annotations

import asyncio
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.config import (
    APP_VERSION,
    BASE_DIR,
    CSP_HEADER,
    EQUIPO_RE,
    backup_scheduler_enabled,
    docs_enabled,
    https_only_enabled,
    logger,
    obtener_secret_key,
)
from app.db import _db_pool, inicializar_base_datos
from app.routers import admin, auth, caja, clinica, pacientes
from app.security import render_template, usuario_actual
from app.services.boveda import (
    BovedaSelladaError,
    obtener_estado_boveda,
    sincronizar_estado_boveda_inicio,
)
from app.services.respaldos import tarea_respaldos_programados


@asynccontextmanager
async def lifespan(app: FastAPI):
    inicializar_base_datos()
    sincronizar_estado_boveda_inicio()
    tarea = None
    if backup_scheduler_enabled():
        tarea = asyncio.create_task(tarea_respaldos_programados())
        logger.info("Scheduler de respaldos en proceso habilitado.")
    else:
        logger.info("Scheduler de respaldos en proceso deshabilitado (usar servicio dedicado `python -m app.scheduler`).")
    try:
        yield
    finally:
        if tarea is not None:
            tarea.cancel()
            try:
                await tarea
            except asyncio.CancelledError:
                pass
        _db_pool.cerrar_todas()


def crear_app() -> FastAPI:
    habilitar_docs = docs_enabled()
    https_only = https_only_enabled()

    application = FastAPI(
        title="Sistema Veterinario (VetsLAN)",
        version=APP_VERSION,
        lifespan=lifespan,
        docs_url="/docs" if habilitar_docs else None,
        redoc_url="/redoc" if habilitar_docs else None,
        openapi_url="/openapi.json" if habilitar_docs else None,
    )

    application.add_middleware(
        SessionMiddleware,
        secret_key=obtener_secret_key(),
        session_cookie="vet_session",
        same_site="lax",
        https_only=https_only,
        max_age=60 * 60 * 12,
    )
    application.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    @application.middleware("http")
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
                secure=https_only,
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        response.headers["Content-Security-Policy"] = CSP_HEADER
        if https_only:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @application.exception_handler(BovedaSelladaError)
    async def manejar_boveda_sellada(request: Request, exc: BovedaSelladaError):
        if request.method == "GET":
            user = None
            try:
                user = usuario_actual(request)
            except Exception:
                user = None
            return render_template(
                request,
                "boveda_sellada.html",
                {"user": user, "boveda": obtener_estado_boveda()},
                status_code=503,
            )
        return JSONResponse(
            status_code=503,
            content={"detail": str(exc) or "Base de datos cerrada con Cifrado Alto."},
        )

    application.include_router(auth.router)
    application.include_router(pacientes.router)
    application.include_router(caja.router)
    application.include_router(clinica.router)
    application.include_router(admin.router)
    return application


app = crear_app()

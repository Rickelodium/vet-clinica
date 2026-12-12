"""Pruebas HTTP de rutas, aislamiento de roles, CSRF y regresiones clave de v1.5.1."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.main import crear_app
from app.routers import admin as admin_router
from app.routers import caja as caja_router
from app.routers import clinica as clinica_router
from app.routers import pacientes as pacientes_router
from app import security
from app.services import tarifas as tarifas_service
from tests.conftest import FakeCursor, make_fake_conn_ctx


def _cliente_sin_lifespan():
    app = crear_app()
    # TestClient sin entrar en context manager evita ejecutar lifespan (sin BD real)
    return TestClient(app, raise_server_exceptions=False)


def test_login_get_devuelve_csp_estricta():
    client = _cliente_sin_lifespan()
    resp = client.get("/login")
    assert resp.status_code == 200
    csp = resp.headers.get("content-security-policy", "")
    assert "'unsafe-inline'" not in csp
    assert "script-src 'self'" in csp
    assert "style-src 'self'" in csp
    assert resp.headers.get("x-frame-options") == "DENY"


def test_csrf_bloquea_post_sin_token():
    client = _cliente_sin_lifespan()
    resp = client.post("/login", data={"username": "admin", "password": "secret"})
    assert resp.status_code == 403


def test_aislamiento_roles_superadmin_bloqueado_en_ficha(monkeypatch):
    client = _cliente_sin_lifespan()
    super_user = {
        "id": 1,
        "username": "admin",
        "nombre_completo": "Super Admin",
        "rol": "SUPERADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: super_user)
    resp = client.get("/paciente/1")
    assert resp.status_code == 403


def test_aislamiento_roles_admin_bloqueado_en_tarifas_y_clinica(monkeypatch):
    client = _cliente_sin_lifespan()
    admin_user = {
        "id": 2,
        "username": "recepcion",
        "nombre_completo": "Recepción",
        "rol": "ADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: admin_user)
    assert client.get("/admin/tarifas").status_code == 403
    assert client.get("/admin/auditoria").status_code == 403

    # Sin CSRF falla 403; anulando verificar_csrf verificamos que el rol ADMIN reciba 403 en ruta VET
    app = client.app
    app.dependency_overrides[security.verificar_csrf] = lambda: None
    resp_hist = client.post(
        "/paciente/1/historia",
        data={"fecha_consulta": "2026-12-12", "motivo": "Control", "diagnostico": "OK", "tratamiento": "Nada"},
    )
    assert resp_hist.status_code == 403


def test_aislamiento_roles_vet_bloqueado_en_caja(monkeypatch):
    client = _cliente_sin_lifespan()
    vet_user = {
        "id": 3,
        "username": "dra.ana",
        "nombre_completo": "Dra. Ana",
        "rol": "VET",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: vet_user)
    client.app.dependency_overrides[security.verificar_csrf] = lambda: None

    resp = client.post("/medicamento/1/cobrar", data={"paciente_id": "1", "precio_lista": "500"})
    assert resp.status_code == 403


def test_segunda_mascota_conserva_plan_existente_sin_cobrar_alta(monkeypatch):
    """Regresión Bug #1: agregar 2da mascota a un Socio Anual NO sobrescribe su plan ni cobra alta."""
    client = _cliente_sin_lifespan()
    admin_user = {
        "id": 2,
        "username": "recepcion",
        "nombre_completo": "Recepción",
        "rol": "ADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: admin_user)
    client.app.dependency_overrides[security.verificar_csrf] = lambda: None

    propietario_existente = {
        "id": 10,
        "nombre_completo": "María Gómez",
        "tipo_cliente": "SOCIO_ANUAL_CONTADO",
        "fecha_ultimo_pago": date(2026, 11, 1),
        "fecha_alta_socio": date(2025, 11, 1),
        "sin_carencia": 1,
    }
    cursor = FakeCursor(responses=[None, propietario_existente])
    cursor.lastrowid = 99
    ctx, conn = make_fake_conn_ctx(cursor)
    monkeypatch.setattr(pacientes_router, "obtener_conexion", ctx)
    monkeypatch.setattr(tarifas_service, "obtener_conexion", ctx)

    resp = client.post(
        "/paciente/nuevo",
        data={
            "dueno_nombre": "María Gómez",
            "dueno_cedula": "34567891",  # Sin puntos ni guiones
            "dueno_telefono": "099123456",
            "tipo_cliente": "PAGO_UNICO",  # Valor por defecto del formulario
            "fecha_ultimo_pago": "2026-12-12",
            "nombre": "Toby",
            "especie": "Perro",
            "raza": "Caniche",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/paciente/99"
    assert conn.committed is True

    sqls = [s for s, _ in cursor.executed]
    # No debe sobrescribir tipo_cliente ni insertar pago duplicado en pagos_planes
    assert not any("tipo_cliente =" in s for s in sqls)
    assert not any("INSERT INTO pagos_planes" in s for s in sqls)
    assert any("INSERT INTO pacientes" in s for s in sqls)


def test_editar_cobro_preserva_fecha_cobro_y_usa_actualizado_en(monkeypatch):
    """Regresión Bug #4: editar un cobro no pisa `fecha_cobro`, sino que actualiza `actualizado_en`."""
    client = _cliente_sin_lifespan()
    admin_user = {
        "id": 2,
        "username": "recepcion",
        "nombre_completo": "Recepción",
        "rol": "ADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: admin_user)
    client.app.dependency_overrides[security.verificar_csrf] = lambda: None

    cursor = FakeCursor(
        responses=[None, {"monto": Decimal("900.00"), "precio_lista": Decimal("1000.00"), "descuento_pct": 10}]
    )
    ctx, conn = make_fake_conn_ctx(cursor)
    monkeypatch.setattr(caja_router, "obtener_conexion", ctx)
    monkeypatch.setattr(tarifas_service, "obtener_conexion", ctx)

    resp = client.post(
        "/medicamento/5/editar-cobro",
        data={"paciente_id": "1", "precio_lista": "1200.50"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert conn.committed is True

    update_sqls = [s for s, _ in cursor.executed if s.startswith("UPDATE suministros_medicamentos")]
    assert len(update_sqls) == 1
    assert "actualizado_en = NOW()" in update_sqls[0]
    assert "fecha_cobro = NOW()" not in update_sqls[0]


def test_superadmin_puede_actualizar_tarifas(monkeypatch):
    client = _cliente_sin_lifespan()
    super_user = {
        "id": 1,
        "username": "admin",
        "nombre_completo": "Super Admin",
        "rol": "SUPERADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: super_user)
    client.app.dependency_overrides[security.verificar_csrf] = lambda: None

    cursor = FakeCursor()
    ctx, conn = make_fake_conn_ctx(cursor)
    monkeypatch.setattr(admin_router, "obtener_conexion", ctx)

    resp = client.post(
        "/admin/tarifas",
        data={
            "precio_pago_unico": "1800",
            "precio_matricula": "1800",
            "precio_socio_mensual": "500",
            "descuento_socio_anual_pct": "20",
            "descuento_socio_tienda_pct": "10",
            "descuento_anual_cirugia_pct": "15",
            "descuento_anual_urgencia_pct": "50",
            "dias_cobertura_mensual": "30",
            "dias_cobertura_anual": "365",
            "dias_tolerancia_anual": "15",
            "dias_baja_impago": "60",
            "dias_carencia_socio": "30",
            "permanencia_minima_meses": "6",
            "dia_tolerancia_mes_siguiente": "15",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/tarifas"
    assert conn.committed is True
    assert any("UPDATE config_tarifas" in s for s, _ in cursor.executed)
    assert any("ACTUALIZAR_TARIFAS" in str(p) for _, p in cursor.executed)


def test_editar_paciente_rechaza_ci_duplicada(monkeypatch):
    client = _cliente_sin_lifespan()
    admin_user = {
        "id": 2,
        "username": "recepcion",
        "nombre_completo": "Recepción",
        "rol": "ADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: admin_user)
    client.app.dependency_overrides[security.verificar_csrf] = lambda: None

    # 1er fetchone: paciente -> propietario_id=10; 2do fetchone: duplicado -> id=20
    cursor = FakeCursor(responses=[{"propietario_id": 10}, {"id": 20, "nombre_completo": "Carlos Ruiz"}])
    ctx, conn = make_fake_conn_ctx(cursor)
    monkeypatch.setattr(pacientes_router, "obtener_conexion", ctx)

    resp = client.post(
        "/paciente/1/editar",
        data={
            "dueno_nombre": "María Gómez",
            "dueno_cedula": "41234567",
            "dueno_telefono": "099123456",
            "nombre": "Luna",
            "especie": "Perro",
            "raza": "Labrador",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert conn.committed is False
    assert not any(s.startswith("UPDATE propietarios") for s, _ in cursor.executed)


def test_render_plantillas_principales_sin_errores_jinja(monkeypatch):
    client = _cliente_sin_lifespan()

    # 1) SUPERADMIN -> /admin/tarifas
    super_user = {
        "id": 1,
        "username": "admin",
        "nombre_completo": "Super Admin",
        "rol": "SUPERADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: super_user)
    cursor_t = FakeCursor(responses=[None])
    ctx_t, _ = make_fake_conn_ctx(cursor_t)
    monkeypatch.setattr(tarifas_service, "obtener_conexion", ctx_t)
    resp_t = client.get("/admin/tarifas")
    assert resp_t.status_code == 200
    assert "Tarifas, Descuentos y Políticas de Socios" in resp_t.text

    # 2) ADMIN -> / (dashboard con paginación)
    admin_user = {
        "id": 2,
        "username": "recepcion",
        "nombre_completo": "Recepción",
        "rol": "ADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: admin_user)
    cursor_idx = FakeCursor(
        responses=[
            {"total": 1},
            [
                {
                    "id": 1,
                    "nombre": "Luna",
                    "especie": "Perro",
                    "raza": "Labrador",
                    "dueno": "María Gómez",
                    "cedula": "3.456.789-1",
                    "telefono": "099123456",
                    "tipo_cliente": "SOCIO",
                    "fecha_ultimo_pago": date.today(),
                    "fecha_alta_socio": date.today(),
                    "sin_carencia": 1,
                }
            ],
            [
                {
                    "id": 10,
                    "paciente_id": 1,
                    "mascota": "Luna",
                    "dueno": "María Gómez",
                    "telefono": "099123456",
                    "tipo_cliente": "SOCIO",
                    "fecha_ultimo_pago": date.today(),
                    "fecha_alta_socio": date.today(),
                    "sin_carencia": 1,
                }
            ],
        ]
    )
    ctx_idx, _ = make_fake_conn_ctx(cursor_idx)
    monkeypatch.setattr(pacientes_router, "obtener_conexion", ctx_idx)
    resp_idx = client.get("/")
    assert resp_idx.status_code == 200
    assert "Luna" in resp_idx.text
    assert "actualizar_plan_si_existe" in resp_idx.text

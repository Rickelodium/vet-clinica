"""Pruebas de seguridad: bcrypt, CSP estricta y rate limiting persistente en BD."""

from __future__ import annotations

from app.config import CSP_HEADER
from app.security import (
    hash_password,
    login_esta_bloqueado,
    registrar_intento_fallido,
    verificar_password,
)
from tests.conftest import FakeCursor, make_fake_conn_ctx


def test_bcrypt_hash_y_verificacion():
    h = hash_password("clave-secreta-2026")
    assert h != "clave-secreta-2026"
    assert verificar_password("clave-secreta-2026", h) is True
    assert verificar_password("otra-clave", h) is False
    assert verificar_password("x", "hash-corrupto") is False


def test_csp_estricta_sin_unsafe_inline():
    assert "'unsafe-inline'" not in CSP_HEADER
    assert "script-src 'self'" in CSP_HEADER
    assert "style-src 'self'" in CSP_HEADER
    assert "frame-ancestors 'none'" in CSP_HEADER


def test_rate_limit_persistente_bloquea_tras_umbral(monkeypatch):
    from app import security

    # Simula 5 intentos para el usuario y 5 para la IP
    cursor = FakeCursor(responses=[{"total": 5}, {"total": 5}])
    ctx, conn = make_fake_conn_ctx(cursor)
    monkeypatch.setattr(security, "obtener_conexion", ctx)

    assert login_esta_bloqueado("192.168.1.50", "admin") is True
    assert conn.committed is True
    assert any("login_intentos" in sql for sql, _ in cursor.executed)


def test_registrar_intento_fallido_inserta_en_bd(monkeypatch):
    from app import security

    cursor = FakeCursor()
    ctx, conn = make_fake_conn_ctx(cursor)
    monkeypatch.setattr(security, "obtener_conexion", ctx)

    registrar_intento_fallido("10.0.0.12", "Recepcion")
    assert conn.committed is True
    assert any("INSERT INTO login_intentos" in sql for sql, _ in cursor.executed)

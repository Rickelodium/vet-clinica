"""Configuración compartida y utilidades de test para VetsLAN."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any

import pytest

# Configurar SECRET_KEY segura de prueba antes de importar la app
os.environ.setdefault("SECRET_KEY", "test-secret-key-muy-larga-y-segura-para-pytest-vetslan-1234567890")
os.environ.setdefault("ENABLE_BACKUP_SCHEDULER", "false")
os.environ.setdefault("VETSLAN_SCRYPT_N", "1024")


class FakeCursor:
    """Cursor mínimo programable para pruebas unitarias e integración sin MariaDB externa."""

    def __init__(self, responses: list[Any] | None = None):
        self.executed: list[tuple[str, Any]] = []
        self._responses = list(responses or [])
        self.rowcount = 1
        self.lastrowid = 1

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql: str, params: Any = None):
        self.executed.append((sql.strip(), params))
        return 1

    def fetchone(self):
        if self._responses:
            return self._responses.pop(0)
        return None

    def fetchall(self):
        if self._responses:
            res = self._responses.pop(0)
            return res if isinstance(res, list) else []
        return []


class FakeConnection:
    def __init__(self, cursor: FakeCursor):
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False

    def cursor(self, *args, **kwargs):
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


def make_fake_conn_ctx(cursor: FakeCursor):
    conn = FakeConnection(cursor)

    @contextmanager
    def _ctx():
        yield conn

    return _ctx, conn


@pytest.fixture(autouse=True)
def limpiar_caches():
    from app.services.boveda import resetear_estado_prueba
    from app.services.tarifas import invalidar_cache_tarifas

    invalidar_cache_tarifas()
    resetear_estado_prueba(cache_inactiva=True)
    yield
    invalidar_cache_tarifas()
    resetear_estado_prueba(cache_inactiva=True)

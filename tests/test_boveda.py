"""Pruebas completas de Bóveda de Cifrado Alto (AES-256-GCM + scrypt) y respaldos .vetenc."""

from __future__ import annotations

import re
import secrets
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import security
from app.config import BLIND_INDEX_PREFIJO, BOVEDA_PREFIJO, PROJECT_DIR, VETENC_MAGIC
from app.main import crear_app
from app.routers import admin as admin_router
from app.routers import pacientes as pacientes_router
from app.services import boveda as boveda_service
from app.services import tarifas as tarifas_service
from tests.conftest import FakeCursor, make_fake_conn_ctx


def _cliente_sin_lifespan() -> TestClient:
    return TestClient(crear_app(), raise_server_exceptions=False)


def _simular_boveda_en_ram(sellada: bool = False) -> bytes:
    """Configura la caché de bóveda activa en memoria (abierta o sellada) para pruebas HTTP."""
    dek = secrets.token_bytes(32)
    boveda_service._memoria.reset_total(
        {
            "activa": True,
            "abierta": not sellada,
            "sellada": sellada,
            "algoritmo": "AES-256-GCM+SCRYPT",
            "kdf_n": 1024,
            "kdf_r": 8,
            "kdf_p": 1,
            "clave_version": 1,
            "activada_en": None,
            "activada_por": "Super Admin",
            "sellada_en": "2026-12-12 06:30:00" if sellada else None,
            "desbloqueada_en": None if sellada else "2026-12-12 06:30:00",
            "actualizada_en": None,
        }
    )
    if not sellada:
        boveda_service._memoria.cargar_dek(dek)
    return dek


# =====================================================================
# 1. PRIMITIVAS CRIPTOGRÁFICAS
# =====================================================================

def test_cifrado_campo_aes256_gcm_roundtrip_y_nonce_unico():
    dek = secrets.token_bytes(32)
    texto = "María Gómez — Alergia a penicilina 🐾"

    c1 = boveda_service.cifrar_texto_con_dek(texto, dek)
    c2 = boveda_service.cifrar_texto_con_dek(texto, dek)

    assert c1.startswith(BOVEDA_PREFIJO)
    assert c2.startswith(BOVEDA_PREFIJO)
    assert c1 != c2  # Nonce aleatorio de 96 bits distinto en cada cifrado
    assert texto not in c1
    assert boveda_service.descifrar_texto_con_dek(c1, dek) == texto
    assert boveda_service.descifrar_texto_con_dek(c2, dek) == texto
    # Idempotente: no vuelve a cifrar un valor ya cifrado
    assert boveda_service.cifrar_texto_con_dek(c1, dek) == c1


def test_cifrado_campo_detecta_manipulacion_y_clave_incorrecta():
    dek1 = secrets.token_bytes(32)
    dek2 = secrets.token_bytes(32)
    cifrado = boveda_service.cifrar_texto_con_dek("Diagnóstico confidencial", dek1)

    with pytest.raises(boveda_service.BovedaError):
        boveda_service.descifrar_texto_con_dek(cifrado, dek2)

    alterado = cifrado[:-2] + ("AA" if not cifrado.endswith("AA") else "BB")
    with pytest.raises(boveda_service.BovedaError):
        boveda_service.descifrar_texto_con_dek(alterado, dek1)


def test_blind_index_determinista_y_opaco():
    dek1 = secrets.token_bytes(32)
    dek2 = secrets.token_bytes(32)
    hk1 = boveda_service._derivar_hmac_key(dek1)
    hk2 = boveda_service._derivar_hmac_key(dek2)

    bi1 = boveda_service.calcular_blind_index_con_key("34567891", hk1)
    bi1_rep = boveda_service.calcular_blind_index_con_key("34567891", hk1)
    bi2 = boveda_service.calcular_blind_index_con_key("34567891", hk2)

    assert bi1.startswith(BLIND_INDEX_PREFIJO)
    assert len(bi1) <= 80
    assert "34567891" not in bi1
    assert bi1 == bi1_rep
    assert bi1 != bi2


def test_codigo_recuperacion_formato_y_normalizacion():
    code = boveda_service.generar_codigo_recuperacion()
    assert code.startswith("VETS-")
    partes = code.split("-")
    assert len(partes) == 9  # VETS + 8 grupos de 4 caracteres
    assert all(len(g) == 4 for g in partes[1:])

    norm1 = boveda_service.normalizar_codigo_recuperacion(code)
    norm2 = boveda_service.normalizar_codigo_recuperacion(code.lower().replace("-", " "))
    norm3 = boveda_service.normalizar_codigo_recuperacion("".join(partes[1:]))
    assert len(norm1) == 32
    assert norm1 == norm2 == norm3


# =====================================================================
# 2. RESPALDOS CIFRADOS PORTABLES (.vetenc)
# =====================================================================

def test_respaldo_vetenc_cifrado_y_descifrado_completo():
    sql_original = (
        "-- Respaldo VetsLAN\n"
        "CREATE TABLE `usuarios` (id INT PRIMARY KEY);\n"
        "INSERT INTO `usuarios` VALUES (1);\n"
    ).encode("utf-8")

    paquete = boveda_service.cifrar_respaldo_bytes(sql_original, "MiClaveSuperSegura2026!", vault_encrypted_db=True)
    assert paquete.startswith(VETENC_MAGIC)
    assert boveda_service.es_respaldo_cifrado(paquete) is True
    assert b"CREATE TABLE" not in paquete

    sql_recuperado, meta = boveda_service.descifrar_respaldo_bytes(paquete, "MiClaveSuperSegura2026!")
    assert sql_recuperado == sql_original
    assert meta["alg"] == "AES-256-GCM"
    assert meta["kdf"] == "scrypt"
    assert meta["vault_encrypted_db"] is True


def test_respaldo_vetenc_rechaza_clave_erronea_y_manipulacion():
    paquete = boveda_service.cifrar_respaldo_bytes(b"SELECT 1;", "ClaveCorrecta123!")

    with pytest.raises(ValueError, match="Contraseña incorrecta"):
        boveda_service.descifrar_respaldo_bytes(paquete, "ClaveEquivocada999!")

    # Alterar último byte del tag GCM debe fallar la autenticación
    alterado = paquete[:-1] + bytes([paquete[-1] ^ 0xFF])
    with pytest.raises(ValueError, match="Contraseña incorrecta|dañado"):
        boveda_service.descifrar_respaldo_bytes(alterado, "ClaveCorrecta123!")

    # Contraseña demasiado corta rechazada
    with pytest.raises(ValueError, match="al menos"):
        boveda_service.cifrar_respaldo_bytes(b"SELECT 1;", "corta")


# =====================================================================
# 3. CIERRE / SELLADO DE BÓVEDA Y AISLAMIENTO DE ROLES
# =====================================================================

def test_boveda_sellada_bloquea_admin_y_vet_pero_permite_superadmin(monkeypatch):
    client = _cliente_sin_lifespan()
    _simular_boveda_en_ram(sellada=True)

    # ADMIN bloqueado con 503 en GET y POST
    admin_user = {
        "id": 2,
        "username": "recepcion",
        "nombre_completo": "Recepción",
        "rol": "ADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: admin_user)
    resp_get = client.get("/")
    assert resp_get.status_code == 503
    assert "Base de Datos Cerrada" in resp_get.text

    client.app.dependency_overrides[security.verificar_csrf] = lambda: None
    resp_post = client.post(
        "/paciente/nuevo",
        data={
            "dueno_nombre": "Test",
            "dueno_cedula": "12345678",
            "dueno_telefono": "099111222",
            "tipo_cliente": "PAGO_UNICO",
            "fecha_ultimo_pago": "2026-12-12",
            "nombre": "Firulais",
            "especie": "Perro",
            "raza": "Mestizo",
        },
    )
    assert resp_post.status_code == 503

    # VET bloqueado con 503 en ficha
    vet_user = {
        "id": 3,
        "username": "dra.ana",
        "nombre_completo": "Dra. Ana",
        "rol": "VET",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: vet_user)
    assert client.get("/paciente/1").status_code == 503

    # SUPERADMIN SÍ puede entrar a /admin/boveda y /admin/usuarios
    super_user = {
        "id": 1,
        "username": "admin",
        "nombre_completo": "Super Admin",
        "rol": "SUPERADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: super_user)
    cursor_u = FakeCursor(responses=[[{"id": 1, "username": "admin", "nombre_completo": "Super Admin", "rol": "SUPERADMIN", "activo": 1}]])
    ctx_u, _ = make_fake_conn_ctx(cursor_u)
    monkeypatch.setattr(admin_router, "obtener_conexion", ctx_u)

    resp_u = client.get("/admin/usuarios")
    assert resp_u.status_code == 200
    assert "BASE DE DATOS CERRADA" in resp_u.text

    cursor_b = FakeCursor(
        responses=[
            {
                "id": 1,
                "activa": 1,
                "sellada": 1,
                "algoritmo": "AES-256-GCM+SCRYPT",
                "kdf_n": 1024,
                "kdf_r": 8,
                "kdf_p": 1,
                "clave_version": 1,
                "activada_en": None,
                "activada_por": "Super Admin",
                "sellada_en": "2026-12-12 06:30:00",
                "desbloqueada_en": None,
                "actualizada_en": None,
            }
        ]
    )
    ctx_b, _ = make_fake_conn_ctx(cursor_b)
    monkeypatch.setattr(boveda_service, "obtener_conexion", ctx_b)

    resp_b = client.get("/admin/boveda")
    assert resp_b.status_code == 200
    assert "Abrir / Desbloquear Base de Datos" in resp_b.text


def test_admin_y_vet_no_pueden_acceder_a_boveda(monkeypatch):
    client = _cliente_sin_lifespan()
    for rol in ("ADMIN", "VET"):
        user = {
            "id": 5,
            "username": f"u_{rol.lower()}",
            "nombre_completo": "Usuario",
            "rol": rol,
            "debe_cambiar_password": False,
        }
        monkeypatch.setattr(security, "usuario_actual", lambda req, u=user: u)
        assert client.get("/admin/boveda").status_code == 403


# =====================================================================
# 4. CIFRADO TRANSPARENTE EN ESCRITURA Y LECTURA/BÚSQUEDA
# =====================================================================

def test_crear_paciente_cifra_campos_y_blind_index_con_boveda_abierta(monkeypatch):
    client = _cliente_sin_lifespan()
    dek = _simular_boveda_en_ram(sellada=False)

    admin_user = {
        "id": 2,
        "username": "recepcion",
        "nombre_completo": "Recepción",
        "rol": "ADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: admin_user)
    client.app.dependency_overrides[security.verificar_csrf] = lambda: None

    # 1er fetchone (tarifas): None; 2do fetchone (propietario por blind index): None (alta nueva)
    cursor = FakeCursor(responses=[None, None])
    cursor.lastrowid = 77
    ctx, conn = make_fake_conn_ctx(cursor)
    monkeypatch.setattr(pacientes_router, "obtener_conexion", ctx)
    monkeypatch.setattr(tarifas_service, "obtener_conexion", ctx)

    resp = client.post(
        "/paciente/nuevo",
        data={
            "dueno_nombre": "Sofía Fernández",
            "dueno_cedula": "4.987.654-3",
            "dueno_telefono": "099888777",
            "tipo_cliente": "SOCIO",
            "fecha_ultimo_pago": "2026-12-12",
            "nombre": "Milo",
            "especie": "Gato",
            "raza": "Europeo",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert conn.committed is True

    insert_prop = [params for sql, params in cursor.executed if sql.startswith("INSERT INTO propietarios")]
    assert len(insert_prop) == 1
    dueno_db, ci_db, ci_idx, tel_db = insert_prop[0][:4]
    assert dueno_db.startswith(BOVEDA_PREFIJO)
    assert ci_db.startswith(BOVEDA_PREFIJO)
    assert tel_db.startswith(BOVEDA_PREFIJO)
    assert ci_idx.startswith(BLIND_INDEX_PREFIJO)
    assert "Sofía" not in dueno_db
    assert "49876543" not in ci_idx
    assert boveda_service.descifrar_texto_con_dek(dueno_db, dek) == "Sofía Fernández"
    assert boveda_service.descifrar_texto_con_dek(ci_db, dek) == "4.987.654-3"

    insert_pac = [params for sql, params in cursor.executed if sql.startswith("INSERT INTO pacientes")]
    assert len(insert_pac) == 1
    assert insert_pac[0][1].startswith(BOVEDA_PREFIJO)
    assert boveda_service.descifrar_texto_con_dek(insert_pac[0][1], dek) == "Milo"


def test_busqueda_dashboard_funciona_con_datos_cifrados_en_bd(monkeypatch):
    client = _cliente_sin_lifespan()
    dek = _simular_boveda_en_ram(sellada=False)

    admin_user = {
        "id": 2,
        "username": "recepcion",
        "nombre_completo": "Recepción",
        "rol": "ADMIN",
        "debe_cambiar_password": False,
    }
    monkeypatch.setattr(security, "usuario_actual", lambda req: admin_user)

    filas_cifradas = [
        {
            "id": 1,
            "nombre": boveda_service.cifrar_texto_con_dek("Luna", dek),
            "especie": boveda_service.cifrar_texto_con_dek("Perro", dek),
            "raza": boveda_service.cifrar_texto_con_dek("Labrador", dek),
            "dueno": boveda_service.cifrar_texto_con_dek("María Gómez", dek),
            "cedula": boveda_service.cifrar_texto_con_dek("3.456.789-1", dek),
            "telefono": boveda_service.cifrar_texto_con_dek("099123456", dek),
            "tipo_cliente": "SOCIO",
            "fecha_ultimo_pago": date.today(),
            "fecha_alta_socio": date.today(),
            "sin_carencia": 1,
        },
        {
            "id": 2,
            "nombre": boveda_service.cifrar_texto_con_dek("Michi", dek),
            "especie": boveda_service.cifrar_texto_con_dek("Gato", dek),
            "raza": boveda_service.cifrar_texto_con_dek("Siamés", dek),
            "dueno": boveda_service.cifrar_texto_con_dek("Carlos Ruiz", dek),
            "cedula": boveda_service.cifrar_texto_con_dek("4.123.456-7", dek),
            "telefono": boveda_service.cifrar_texto_con_dek("098654321", dek),
            "tipo_cliente": "PAGO_UNICO",
            "fecha_ultimo_pago": date.today(),
            "fecha_alta_socio": None,
            "sin_carencia": 0,
        },
    ]
    resumen_rows = [
        {
            "id": 10,
            "paciente_id": 1,
            "mascota_nombre": boveda_service.cifrar_texto_con_dek("Luna", dek),
            "dueno": boveda_service.cifrar_texto_con_dek("María Gómez", dek),
            "telefono": boveda_service.cifrar_texto_con_dek("099123456", dek),
            "tipo_cliente": "SOCIO",
            "fecha_ultimo_pago": date.today(),
            "fecha_alta_socio": date.today(),
            "sin_carencia": 1,
        }
    ]

    # 1) tarifas -> None; 2) listado pacientes -> filas_cifradas; 3) resumen -> resumen_rows
    cursor = FakeCursor(responses=[None, filas_cifradas, resumen_rows])
    ctx, _ = make_fake_conn_ctx(cursor)
    monkeypatch.setattr(pacientes_router, "obtener_conexion", ctx)
    monkeypatch.setattr(tarifas_service, "obtener_conexion", ctx)

    resp = client.get("/?q=34567891")
    assert resp.status_code == 200
    assert "Luna" in resp.text
    assert "María Gómez" in resp.text
    assert "Michi" not in resp.text
    assert BOVEDA_PREFIJO not in resp.text


# =====================================================================
# 5. AUDITORÍA CSP ESTRICTA EN TODAS LAS PLANTILLAS HTML
# =====================================================================

def test_todas_las_plantillas_cumplen_csp_estricta_sin_inline():
    templates_dir = Path(PROJECT_DIR) / "app" / "templates"
    archivos = sorted(templates_dir.glob("*.html"))
    assert len(archivos) >= 11

    inline_style_re = re.compile(r"\sstyle\s*=", re.IGNORECASE)
    inline_handler_re = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)
    inline_script_re = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
    style_tag_re = re.compile(r"<style\b", re.IGNORECASE)

    for tpl in archivos:
        html = tpl.read_text(encoding="utf-8")
        assert not style_tag_re.search(html), f"Etiqueta <style> inline detectada en {tpl.name}"
        assert not inline_style_re.search(html), f"Atributo style= inline detectado en {tpl.name}"
        assert not inline_handler_re.search(html), f"Handler on*= inline detectado en {tpl.name}"
        assert not inline_script_re.search(html), f"Bloque <script> inline detectado en {tpl.name}"


def test_ciclo_de_vida_completo_envelope_password_y_recovery(monkeypatch):
    """Verifica envolver/desenvolver DEK con contraseña maestra, código de recuperación y rotación."""
    from contextlib import contextmanager

    @contextmanager
    def _fake_lock(_name, timeout_segundos=0):
        yield True

    monkeypatch.setattr(boveda_service, "bloqueo_distribuido", _fake_lock)

    # 1) Activar bóveda sobre 1 propietario y 0 registros en otras tablas
    prop_row = {
        "id": 1,
        "nombre_completo": "Ana Pérez",
        "cedula": "3.111.222-3",
        "cedula_normalizada": "31112223",
        "telefono": "099000111",
    }
    # Responses: config_boveda (inactiva), propietarios, pacientes, historias, suministros, pagos, auditoria
    cursor_act = FakeCursor(responses=[{"id": 1, "activa": 0}, [prop_row], [], [], [], [], []])
    ctx_act, conn_act = make_fake_conn_ctx(cursor_act)
    monkeypatch.setattr(boveda_service, "obtener_conexion", ctx_act)

    res = boveda_service.activar_boveda_sync(
        "MiPassMaestra2026!",
        "Super Admin",
        sellar_inmediatamente=True,
        crear_respaldo_cifrado=False,
    )
    assert conn_act.committed is True
    assert res["registros_cifrados"] == 1
    assert res["sellada"] is True
    assert res["recovery_code"].startswith("VETS-")
    assert boveda_service._memoria.tiene_dek() is False

    # Capturar la fila guardada en UPDATE config_boveda
    upd_cfg = [params for sql, params in cursor_act.executed if "UPDATE config_boveda" in sql][0]
    cfg_guardada = {
        "id": 1,
        "activa": 1,
        "sellada": upd_cfg[0],
        "algoritmo": "AES-256-GCM+SCRYPT",
        "kdf_n": upd_cfg[1],
        "kdf_r": upd_cfg[2],
        "kdf_p": upd_cfg[3],
        "salt_password": upd_cfg[4],
        "dek_envuelta_password": upd_cfg[5],
        "salt_recovery": upd_cfg[6],
        "dek_envuelta_recovery": upd_cfg[7],
        "verificador_dek": upd_cfg[8],
        "clave_version": 1,
    }
    upd_prop = [params for sql, params in cursor_act.executed if "UPDATE propietarios" in sql][0]
    assert upd_prop[0].startswith(BOVEDA_PREFIJO)
    assert upd_prop[2].startswith(BLIND_INDEX_PREFIJO)

    # 2) Desbloquear con contraseña incorrecta debe fallar
    cursor_fail = FakeCursor(responses=[dict(cfg_guardada)])
    ctx_fail, _ = make_fake_conn_ctx(cursor_fail)
    monkeypatch.setattr(boveda_service, "obtener_conexion", ctx_fail)
    with pytest.raises(boveda_service.BovedaClaveInvalidaError):
        boveda_service.desbloquear_boveda_sync("PasswordIncorrecta!", usar_recovery=False)

    # 3) Desbloquear con contraseña correcta carga DEK en RAM y descifra propietario
    cursor_ok = FakeCursor(responses=[dict(cfg_guardada)])
    ctx_ok, conn_ok = make_fake_conn_ctx(cursor_ok)
    monkeypatch.setattr(boveda_service, "obtener_conexion", ctx_ok)
    boveda_service.desbloquear_boveda_sync("MiPassMaestra2026!", usar_recovery=False)
    assert conn_ok.committed is True
    assert boveda_service._memoria.tiene_dek() is True
    assert boveda_service.descifrar_campo(upd_prop[0]) == "Ana Pérez"

    # 4) Sellar borra DEK de RAM
    cursor_seal = FakeCursor(responses=[{"activa": 1}])
    ctx_seal, _ = make_fake_conn_ctx(cursor_seal)
    monkeypatch.setattr(boveda_service, "obtener_conexion", ctx_seal)
    boveda_service.sellar_boveda_sync()
    assert boveda_service._memoria.tiene_dek() is False

    # 5) Desbloquear con Código de Recuperación (en minúsculas y sin guiones) funciona
    cursor_rec = FakeCursor(responses=[dict(cfg_guardada)])
    ctx_rec, _ = make_fake_conn_ctx(cursor_rec)
    monkeypatch.setattr(boveda_service, "obtener_conexion", ctx_rec)
    boveda_service.desbloquear_boveda_sync(res["recovery_code"].lower().replace("-", " "), usar_recovery=True)
    assert boveda_service._memoria.tiene_dek() is True
    assert boveda_service.descifrar_campo(upd_prop[1]) == "3.111.222-3"

    # 6) Cambiar contraseña maestra usando el Código de Recuperación
    cursor_rot = FakeCursor(responses=[dict(cfg_guardada)])
    ctx_rot, conn_rot = make_fake_conn_ctx(cursor_rot)
    monkeypatch.setattr(boveda_service, "obtener_conexion", ctx_rot)
    nuevo_rec = boveda_service.cambiar_clave_boveda_sync(
        res["recovery_code"],
        "NuevaClaveUltraFuerte2026!",
        usar_recovery=True,
        rotar_recovery=True,
    )
    assert conn_rot.committed is True
    assert nuevo_rec is not None and nuevo_rec.startswith("VETS-") and nuevo_rec != res["recovery_code"]

    # Verificar que la nueva clave maestra desencripta la misma DEK
    upd_rot = [params for sql, params in cursor_rot.executed if "UPDATE config_boveda" in sql][0]
    cfg_rotada = {
        **cfg_guardada,
        "kdf_n": upd_rot[0],
        "kdf_r": upd_rot[1],
        "kdf_p": upd_rot[2],
        "salt_password": upd_rot[3],
        "dek_envuelta_password": upd_rot[4],
        "salt_recovery": upd_rot[5],
        "dek_envuelta_recovery": upd_rot[6],
    }
    boveda_service.sellar_en_memoria()
    cursor_new = FakeCursor(responses=[dict(cfg_rotada)])
    ctx_new, _ = make_fake_conn_ctx(cursor_new)
    monkeypatch.setattr(boveda_service, "obtener_conexion", ctx_new)
    boveda_service.desbloquear_boveda_sync("NuevaClaveUltraFuerte2026!", usar_recovery=False)
    assert boveda_service.descifrar_campo(upd_prop[0]) == "Ana Pérez"


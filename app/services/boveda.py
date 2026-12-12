"""Bóveda de Cifrado Alto (AES-256-GCM + scrypt) y respaldos cifrados .vetenc.

Características de seguridad:
- Cifrado de sobre (Envelope Encryption): una DEK aleatoria de 256 bits cifra los
  campos sensibles en MariaDB con AES-256-GCM (nonce aleatorio de 96 bits por valor).
- La DEK se envuelve por separado con dos KEKs derivadas mediante scrypt:
    1) Contraseña maestra elegida por el SUPERADMIN.
    2) Código de Recuperación imprimible de 160 bits (mostrado una sola vez).
- Ni la contraseña maestra, ni el código de recuperación ni la DEK sin envolver
  se guardan jamás en disco, BD ni variables de entorno: la DEK vive solo en RAM.
- Al sellar ("Cerrar Base") o reiniciar el servidor, la DEK se borra de RAM y la
  clínica queda bloqueada hasta que SUPERADMIN vuelva a desbloquearla.
- Búsquedas exactas y unicidad de C.I. se mantienen con Blind Index HMAC-SHA256.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time
import zlib
from datetime import datetime
from typing import Any, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from app.config import (
    BACKUP_DIR,
    BLIND_INDEX_PREFIJO,
    BOVEDA_MIN_PASSWORD_LEN,
    BOVEDA_PREFIJO,
    BOVEDA_SCRYPT_N,
    BOVEDA_SCRYPT_P,
    BOVEDA_SCRYPT_R,
    MAX_RESTORE_BYTES,
    VETENC_MAGIC,
    logger,
)
from app.db import bloqueo_distribuido, obtener_conexion
from app.services.planes import normalizar_cedula
from app.services.tarifas import invalidar_cache_resumen

_AAD_DEK_PASS = b"vetslan-dek-pass-v1"
_AAD_DEK_RECOVERY = b"vetslan-dek-recovery-v1"
_VERIFY_LABEL = b"vetslan-vault-verify-v1"
_BLIND_KEY_LABEL = b"vetslan-blind-index-key-v1"

# Alfabeto Base32 sin caracteres ambiguos (sin 0, O, 1, I)
_RECOVERY_ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_ESTADO_CACHE_TTL_SEG = 5.0

TABLAS_CAMPOS_CIFRADOS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("propietarios", ("nombre_completo", "cedula", "telefono")),
    ("pacientes", ("nombre", "especie", "raza", "alergias_notas")),
    ("historias_clinicas", ("motivo", "diagnostico", "tratamiento", "alimento_racion")),
    ("suministros_medicamentos", ("medicamento", "cantidad")),
    ("pagos_planes", ("detalle",)),
    ("auditoria_logs", ("detalle",)),
)


class BovedaError(RuntimeError):
    """Error genérico de la Bóveda de Cifrado Alto."""


class BovedaSelladaError(BovedaError):
    """La base de datos está cifrada y cerrada/sellada (sin DEK en RAM)."""


class BovedaClaveInvalidaError(ValueError):
    """La contraseña maestra o el código de recuperación es incorrecto."""


class _EstadoMemoriaBoveda:
    """Contenedor thread-safe para la DEK activa en RAM y caché de metadatos."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._dek: Optional[bytearray] = None
        self._hmac_key: Optional[bytearray] = None
        self._estado_cache: Optional[dict[str, Any]] = None
        self._cache_ts: float = 0.0

    def cargar_dek(self, dek_bytes: bytes) -> None:
        if len(dek_bytes) != 32:
            raise ValueError("La DEK debe tener exactamente 32 bytes (256 bits).")
        hmac_k = hmac.new(dek_bytes, _BLIND_KEY_LABEL, hashlib.sha256).digest()
        with self._lock:
            self._borrar_claves_unsafe()
            self._dek = bytearray(dek_bytes)
            self._hmac_key = bytearray(hmac_k)

    def limpiar_dek(self) -> None:
        with self._lock:
            self._borrar_claves_unsafe()

    def _borrar_claves_unsafe(self) -> None:
        if self._dek is not None:
            for i in range(len(self._dek)):
                self._dek[i] = 0
            self._dek = None
        if self._hmac_key is not None:
            for i in range(len(self._hmac_key)):
                self._hmac_key[i] = 0
            self._hmac_key = None

    def obtener_dek(self) -> Optional[bytes]:
        with self._lock:
            return bytes(self._dek) if self._dek is not None else None

    def obtener_hmac_key(self) -> Optional[bytes]:
        with self._lock:
            return bytes(self._hmac_key) if self._hmac_key is not None else None

    def tiene_dek(self) -> bool:
        with self._lock:
            return self._dek is not None

    def leer_cache(self) -> Optional[dict[str, Any]]:
        with self._lock:
            if self._estado_cache is not None and (time.monotonic() - self._cache_ts) < _ESTADO_CACHE_TTL_SEG:
                return dict(self._estado_cache)
            return None

    def guardar_cache(self, estado: dict[str, Any]) -> None:
        with self._lock:
            self._estado_cache = dict(estado)
            self._cache_ts = time.monotonic()

    def invalidar_cache(self) -> None:
        with self._lock:
            self._estado_cache = None
            self._cache_ts = 0.0

    def reset_total(self, estado_inactivo: Optional[dict[str, Any]] = None) -> None:
        with self._lock:
            self._borrar_claves_unsafe()
            if estado_inactivo is not None:
                self._estado_cache = dict(estado_inactivo)
                self._cache_ts = time.monotonic()
            else:
                self._estado_cache = None
                self._cache_ts = 0.0


_memoria = _EstadoMemoriaBoveda()


def _estado_base_inactivo() -> dict[str, Any]:
    return {
        "activa": False,
        "abierta": False,
        "sellada": False,
        "algoritmo": "AES-256-GCM+SCRYPT",
        "kdf_n": BOVEDA_SCRYPT_N,
        "kdf_r": BOVEDA_SCRYPT_R,
        "kdf_p": BOVEDA_SCRYPT_P,
        "clave_version": 0,
        "activada_en": None,
        "activada_por": None,
        "sellada_en": None,
        "desbloqueada_en": None,
        "actualizada_en": None,
    }


def resetear_estado_prueba(cache_inactiva: bool = True) -> None:
    """Limpia la RAM de la bóveda (uso exclusivo en tests)."""
    _memoria.reset_total(_estado_base_inactivo() if cache_inactiva else None)


def sellar_en_memoria() -> None:
    """Borra inmediatamente la DEK de RAM e invalida la caché de estado."""
    _memoria.limpiar_dek()
    _memoria.invalidar_cache()
    invalidar_cache_resumen()


# =====================================================================
# PRIMITIVAS CRIPTOGRÁFICAS (AES-256-GCM + SCRYPT + ENVELOPE)
# =====================================================================

def _derivar_kek(secreto: str, salt: bytes, kdf_n: int, kdf_r: int, kdf_p: int) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=int(kdf_n), r=int(kdf_r), p=int(kdf_p))
    return kdf.derive(secreto.encode("utf-8"))


def generar_codigo_recuperacion() -> str:
    """Genera un Código de Recuperación de 160 bits en grupos legibles (32 caracteres)."""
    chars = [secrets.choice(_RECOVERY_ALFABETO) for _ in range(32)]
    grupos = ["".join(chars[i : i + 4]) for i in range(0, 32, 4)]
    return "VETS-" + "-".join(grupos)


def normalizar_codigo_recuperacion(codigo: str) -> str:
    """Normaliza un código de recuperación tolerando espacios, minúsculas y guiones."""
    limpio = "".join(ch for ch in (codigo or "").upper() if ch.isalnum())
    if limpio.startswith("VETS") and len(limpio) == 36:
        limpio = limpio[4:]
    return limpio


def _envolver_dek(dek: bytes, kek: bytes, aad: bytes) -> str:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(kek).encrypt(nonce, dek, aad)
    return base64.b64encode(nonce + ct).decode("ascii")


def _desenvolver_dek(envuelta_b64: str, kek: bytes, aad: bytes) -> bytes:
    try:
        raw = base64.b64decode(envuelta_b64.encode("ascii"))
        if len(raw) <= 28:
            raise BovedaClaveInvalidaError("Clave envuelta corrupta.")
        nonce, ct = raw[:12], raw[12:]
        return AESGCM(kek).decrypt(nonce, ct, aad)
    except InvalidTag as exc:
        raise BovedaClaveInvalidaError("Contraseña o código de recuperación incorrecto.") from exc
    except Exception as exc:
        if isinstance(exc, BovedaClaveInvalidaError):
            raise
        raise BovedaClaveInvalidaError("No se pudo descifrar la clave de bóveda.") from exc


def _calcular_verificador_dek(dek: bytes) -> str:
    return hmac.new(dek, _VERIFY_LABEL, hashlib.sha256).hexdigest()


def _derivar_hmac_key(dek: bytes) -> bytes:
    return hmac.new(dek, _BLIND_KEY_LABEL, hashlib.sha256).digest()


def validar_fortaleza_clave(clave: str) -> None:
    if not clave or len(clave) < BOVEDA_MIN_PASSWORD_LEN:
        raise ValueError(f"La contraseña de cifrado alto debe tener al menos {BOVEDA_MIN_PASSWORD_LEN} caracteres.")
    if len(clave) > 256:
        raise ValueError("La contraseña de cifrado alto no puede superar los 256 caracteres.")


def cifrar_texto_con_dek(valor: Optional[str], dek: bytes) -> Optional[str]:
    if valor is None:
        return None
    texto = str(valor)
    if texto == "" or texto.startswith(BOVEDA_PREFIJO):
        return texto
    nonce = secrets.token_bytes(12)
    ct = AESGCM(dek).encrypt(nonce, texto.encode("utf-8"), None)
    return BOVEDA_PREFIJO + base64.b64encode(nonce + ct).decode("ascii")


def descifrar_texto_con_dek(valor: Optional[str], dek: bytes) -> Optional[str]:
    if valor is None or not isinstance(valor, str) or not valor.startswith(BOVEDA_PREFIJO):
        return valor
    b64_payload = valor[len(BOVEDA_PREFIJO) :]
    try:
        raw = base64.b64decode(b64_payload.encode("ascii"))
        nonce, ct = raw[:12], raw[12:]
        return AESGCM(dek).decrypt(nonce, ct, None).decode("utf-8")
    except Exception as exc:
        raise BovedaError("No se pudo descifrar un campo protegido en la base de datos.") from exc


def calcular_blind_index_con_key(cedula_norm: str, hmac_key: bytes) -> str:
    if not cedula_norm:
        return ""
    if cedula_norm.startswith(BLIND_INDEX_PREFIJO):
        return cedula_norm
    digest = hmac.new(hmac_key, cedula_norm.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{BLIND_INDEX_PREFIJO}{digest}"


# =====================================================================
# ESTADO Y CONSULTAS DE BÓVEDA
# =====================================================================

def _construir_estado_desde_fila(fila: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not fila or not fila.get("activa"):
        if _memoria.tiene_dek():
            _memoria.limpiar_dek()
        return _estado_base_inactivo()

    db_sellada = bool(fila.get("sellada"))
    if db_sellada and _memoria.tiene_dek():
        _memoria.limpiar_dek()

    abierta = (not db_sellada) and _memoria.tiene_dek()
    sellada = not abierta

    return {
        "activa": True,
        "abierta": abierta,
        "sellada": sellada,
        "algoritmo": str(fila.get("algoritmo") or "AES-256-GCM+SCRYPT"),
        "kdf_n": int(fila.get("kdf_n") or BOVEDA_SCRYPT_N),
        "kdf_r": int(fila.get("kdf_r") or BOVEDA_SCRYPT_R),
        "kdf_p": int(fila.get("kdf_p") or BOVEDA_SCRYPT_P),
        "clave_version": int(fila.get("clave_version") or 1),
        "activada_en": fila.get("activada_en"),
        "activada_por": fila.get("activada_por"),
        "sellada_en": fila.get("sellada_en"),
        "desbloqueada_en": fila.get("desbloqueada_en"),
        "actualizada_en": fila.get("actualizada_en"),
    }


def sincronizar_estado_boveda_inicio() -> dict[str, Any]:
    """Sincroniza el estado de la bóveda al arrancar la aplicación.

    Al iniciar el proceso la RAM no contiene la DEK, por lo que si la bóveda
    estaba activa siempre inicia SELLADA (cerrada) hasta que SUPERADMIN la abra.
    """
    _memoria.limpiar_dek()
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM config_boveda WHERE id = 1 LIMIT 1")
            fila = cursor.fetchone()
            if fila and fila.get("activa") and not fila.get("sellada"):
                cursor.execute("UPDATE config_boveda SET sellada = 1, sellada_en = NOW() WHERE id = 1")
                conn.commit()
                fila["sellada"] = 1
                logger.info("Bóveda de Cifrado Alto detectada activa: iniciando en modo CERRADO (sellada).")
    estado = _construir_estado_desde_fila(fila)
    _memoria.guardar_cache(estado)
    return estado


def obtener_estado_boveda(forzar_recarga: bool = False) -> dict[str, Any]:
    if not forzar_recarga:
        cacheado = _memoria.leer_cache()
        if cacheado is not None:
            # Revalidar contra RAM actual (en caso de sellado/desbloqueo reciente)
            if cacheado["activa"]:
                abierta = (not cacheado["sellada"]) and _memoria.tiene_dek()
                cacheado["abierta"] = abierta
                cacheado["sellada"] = not abierta
            return cacheado

    prev = _memoria.leer_cache()
    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM config_boveda WHERE id = 1 LIMIT 1")
                fila = cursor.fetchone()
        estado = _construir_estado_desde_fila(fila)
        _memoria.guardar_cache(estado)
        return estado
    except Exception:
        logger.exception("Error consultando config_boveda")
        if prev and prev.get("activa"):
            # Fail-closed si se sabía que la bóveda estaba activa
            return {**prev, "abierta": False, "sellada": True}
        return _estado_base_inactivo()


def boveda_activa() -> bool:
    return bool(obtener_estado_boveda()["activa"])


def boveda_esta_sellada() -> bool:
    return bool(obtener_estado_boveda()["sellada"])


def boveda_esta_abierta() -> bool:
    return bool(obtener_estado_boveda()["abierta"])


# =====================================================================
# HELPERS TRANSPARENTES PARA ROUTERS (ESCRITURA / LECTURA)
# =====================================================================

def cifrar_campo(valor: Optional[str]) -> Optional[str]:
    """Cifra un campo si la bóveda está activa; lo deja intacto si está desactivada."""
    estado = obtener_estado_boveda()
    if not estado["activa"]:
        return valor
    dek = _memoria.obtener_dek()
    if dek is None or estado["sellada"]:
        raise BovedaSelladaError("La base de datos está cerrada con Cifrado Alto.")
    return cifrar_texto_con_dek(valor, dek)


def cifrar_campo_si_abierta(valor: Optional[str]) -> Optional[str]:
    """Cifra un campo solo si la bóveda está activa y abierta (útil para auditoría de login/bóveda)."""
    estado = obtener_estado_boveda()
    if not estado["activa"] or estado["sellada"]:
        return valor
    dek = _memoria.obtener_dek()
    if dek is None:
        return valor
    return cifrar_texto_con_dek(valor, dek)


def descifrar_campo(valor: Optional[str], fallback_sellada: Optional[str] = None) -> Optional[str]:
    """Descifra un campo si comienza con ENCv1:; si no está cifrado lo devuelve igual."""
    if valor is None or not isinstance(valor, str) or not valor.startswith(BOVEDA_PREFIJO):
        return valor
    dek = _memoria.obtener_dek()
    if dek is None:
        if fallback_sellada is not None:
            return fallback_sellada
        raise BovedaSelladaError("La base de datos está cerrada con Cifrado Alto.")
    return descifrar_texto_con_dek(valor, dek)


def descifrar_fila(
    fila: Optional[dict[str, Any]],
    campos: tuple[str, ...],
    fallback_sellada: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    if not fila:
        return fila
    for campo in campos:
        if campo in fila and isinstance(fila[campo], str) and fila[campo].startswith(BOVEDA_PREFIJO):
            fila[campo] = descifrar_campo(fila[campo], fallback_sellada=fallback_sellada)
    return fila


def cedula_para_indice(cedula_norm: str) -> str:
    """Devuelve `cedula_norm` en plano si la bóveda está inactiva, o Blind Index HMAC si está activa."""
    if not cedula_norm:
        return ""
    estado = obtener_estado_boveda()
    if not estado["activa"]:
        return cedula_norm
    hmac_key = _memoria.obtener_hmac_key()
    if hmac_key is None or estado["sellada"]:
        raise BovedaSelladaError("La base de datos está cerrada con Cifrado Alto.")
    return calcular_blind_index_con_key(cedula_norm, hmac_key)


# =====================================================================
# OPERACIONES DE CICLO DE VIDA DE LA BÓVEDA (SUPERADMIN)
# =====================================================================

def _desenvolver_dek_desde_fila(
    fila: dict[str, Any],
    secreto: str,
    usar_recovery: bool = False,
) -> bytes:
    kdf_n = int(fila["kdf_n"])
    kdf_r = int(fila["kdf_r"])
    kdf_p = int(fila["kdf_p"])

    if usar_recovery:
        salt_b64 = fila.get("salt_recovery")
        envuelta = fila.get("dek_envuelta_recovery")
        aad = _AAD_DEK_RECOVERY
        secreto_eff = normalizar_codigo_recuperacion(secreto)
    else:
        salt_b64 = fila.get("salt_password")
        envuelta = fila.get("dek_envuelta_password")
        aad = _AAD_DEK_PASS
        secreto_eff = secreto

    if not salt_b64 or not envuelta or not secreto_eff:
        raise BovedaClaveInvalidaError("Clave o código de recuperación inválido.")

    salt = base64.b64decode(salt_b64.encode("ascii"))
    kek = _derivar_kek(secreto_eff, salt, kdf_n, kdf_r, kdf_p)
    dek = _desenvolver_dek(envuelta, kek, aad)

    verif_esperado = fila.get("verificador_dek") or ""
    if verif_esperado and not hmac.compare_digest(_calcular_verificador_dek(dek), verif_esperado):
        raise BovedaClaveInvalidaError("La verificación de integridad de la clave falló.")
    return dek


def activar_boveda_sync(
    clave_maestra: str,
    usuario_nombre: str,
    sellar_inmediatamente: bool = False,
    crear_respaldo_cifrado: bool = True,
) -> dict[str, Any]:
    """Activa el Cifrado Alto en toda la BD de forma atómica y devuelve el Código de Recuperación."""
    validar_fortaleza_clave(clave_maestra)

    with bloqueo_distribuido("vetslan_boveda", timeout_segundos=0) as adquirido:
        if not adquirido:
            raise BovedaError("Ya hay una operación de cifrado en curso. Espera a que finalice.")

        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM config_boveda WHERE id = 1 FOR UPDATE")
                cfg = cursor.fetchone()
                if cfg and cfg.get("activa"):
                    raise BovedaError("La Bóveda de Cifrado Alto ya se encuentra activa.")

        respaldo_archivo: Optional[str] = None
        if crear_respaldo_cifrado:
            from app.services.respaldos import guardar_respaldo_cifrado_sync

            respaldo_archivo = guardar_respaldo_cifrado_sync(
                clave_maestra,
                prefijo="respaldo_pre_cifrado",
            )

        dek = secrets.token_bytes(32)
        hmac_key = _derivar_hmac_key(dek)
        recovery_code = generar_codigo_recuperacion()
        recovery_norm = normalizar_codigo_recuperacion(recovery_code)

        kdf_n, kdf_r, kdf_p = BOVEDA_SCRYPT_N, BOVEDA_SCRYPT_R, BOVEDA_SCRYPT_P
        salt_pass = secrets.token_bytes(16)
        salt_rec = secrets.token_bytes(16)

        kek_pass = _derivar_kek(clave_maestra, salt_pass, kdf_n, kdf_r, kdf_p)
        kek_rec = _derivar_kek(recovery_norm, salt_rec, kdf_n, kdf_r, kdf_p)

        dek_env_pass = _envolver_dek(dek, kek_pass, _AAD_DEK_PASS)
        dek_env_rec = _envolver_dek(dek, kek_rec, _AAD_DEK_RECOVERY)
        verificador = _calcular_verificador_dek(dek)

        registros_cifrados = 0
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                # 1) Propietarios (campos + blind index en cedula_normalizada)
                cursor.execute("SELECT id, nombre_completo, cedula, cedula_normalizada, telefono FROM propietarios")
                for fila in cursor.fetchall():
                    ced_plana = fila["cedula"] or ""
                    ced_norm = fila["cedula_normalizada"] or normalizar_cedula(ced_plana)
                    blind_ci = (
                        calcular_blind_index_con_key(ced_norm, hmac_key)
                        if fila["cedula_normalizada"]
                        else None
                    )
                    cursor.execute(
                        """UPDATE propietarios
                           SET nombre_completo = %s, cedula = %s, cedula_normalizada = %s, telefono = %s
                           WHERE id = %s""",
                        (
                            cifrar_texto_con_dek(fila["nombre_completo"], dek),
                            cifrar_texto_con_dek(fila["cedula"], dek),
                            blind_ci,
                            cifrar_texto_con_dek(fila["telefono"], dek),
                            fila["id"],
                        ),
                    )
                    registros_cifrados += 1

                # 2) Resto de tablas sensibles
                for tabla, campos in TABLAS_CAMPOS_CIFRADOS[1:]:
                    cols_sql = ", ".join(campos)
                    cursor.execute(f"SELECT id, {cols_sql} FROM {tabla}")
                    set_sql = ", ".join(f"{c} = %s" for c in campos)
                    for fila in cursor.fetchall():
                        valores = [cifrar_texto_con_dek(fila[c], dek) for c in campos]
                        valores.append(fila["id"])
                        cursor.execute(f"UPDATE {tabla} SET {set_sql} WHERE id = %s", tuple(valores))
                        registros_cifrados += 1

                sellada_val = 1 if sellar_inmediatamente else 0
                cursor.execute(
                    """UPDATE config_boveda
                       SET activa = 1,
                           sellada = %s,
                           algoritmo = 'AES-256-GCM+SCRYPT',
                           kdf_n = %s,
                           kdf_r = %s,
                           kdf_p = %s,
                           salt_password = %s,
                           dek_envuelta_password = %s,
                           salt_recovery = %s,
                           dek_envuelta_recovery = %s,
                           verificador_dek = %s,
                           clave_version = clave_version + 1,
                           activada_en = NOW(),
                           activada_por = %s,
                           sellada_en = IF(%s = 1, NOW(), NULL),
                           desbloqueada_en = IF(%s = 0, NOW(), NULL),
                           actualizada_en = NOW()
                       WHERE id = 1""",
                    (
                        sellada_val,
                        kdf_n,
                        kdf_r,
                        kdf_p,
                        base64.b64encode(salt_pass).decode("ascii"),
                        dek_env_pass,
                        base64.b64encode(salt_rec).decode("ascii"),
                        dek_env_rec,
                        verificador,
                        usuario_nombre[:120],
                        sellada_val,
                        sellada_val,
                    ),
                )
            conn.commit()

        if sellar_inmediatamente:
            _memoria.limpiar_dek()
        else:
            _memoria.cargar_dek(dek)
        _memoria.invalidar_cache()
        invalidar_cache_resumen()

        return {
            "recovery_code": recovery_code,
            "registros_cifrados": registros_cifrados,
            "sellada": sellar_inmediatamente,
            "respaldo_archivo": respaldo_archivo,
        }


def sellar_boveda_sync() -> None:
    """Cierra/sella la bóveda: limpia la DEK de RAM y bloquea operación de ADMIN/VET."""
    with bloqueo_distribuido("vetslan_boveda", timeout_segundos=10):
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT activa FROM config_boveda WHERE id = 1 LIMIT 1")
                cfg = cursor.fetchone()
                if not cfg or not cfg.get("activa"):
                    raise BovedaError("La Bóveda de Cifrado Alto no está activa.")
                cursor.execute("UPDATE config_boveda SET sellada = 1, sellada_en = NOW() WHERE id = 1")
            conn.commit()
        _memoria.limpiar_dek()
        _memoria.invalidar_cache()
        invalidar_cache_resumen()


def desbloquear_boveda_sync(secreto: str, usar_recovery: bool = False) -> None:
    """Desbloquea la bóveda cargando la DEK únicamente en RAM."""
    with bloqueo_distribuido("vetslan_boveda", timeout_segundos=10):
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM config_boveda WHERE id = 1 LIMIT 1")
                cfg = cursor.fetchone()
                if not cfg or not cfg.get("activa"):
                    raise BovedaError("La Bóveda de Cifrado Alto no está activa.")

                dek = _desenvolver_dek_desde_fila(cfg, secreto, usar_recovery=usar_recovery)
                cursor.execute("UPDATE config_boveda SET sellada = 0, desbloqueada_en = NOW() WHERE id = 1")
            conn.commit()

        _memoria.cargar_dek(dek)
        _memoria.invalidar_cache()
        invalidar_cache_resumen()


def cambiar_clave_boveda_sync(
    secreto_actual: str,
    nueva_clave: str,
    usar_recovery: bool = False,
    rotar_recovery: bool = False,
) -> Optional[str]:
    """Cambia la contraseña maestra de la bóveda (re-envuelve la DEK sin re-cifrar filas)."""
    validar_fortaleza_clave(nueva_clave)

    with bloqueo_distribuido("vetslan_boveda", timeout_segundos=10):
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM config_boveda WHERE id = 1 FOR UPDATE")
                cfg = cursor.fetchone()
                if not cfg or not cfg.get("activa"):
                    raise BovedaError("La Bóveda de Cifrado Alto no está activa.")

                dek = _desenvolver_dek_desde_fila(cfg, secreto_actual, usar_recovery=usar_recovery)
                kdf_n, kdf_r, kdf_p = BOVEDA_SCRYPT_N, BOVEDA_SCRYPT_R, BOVEDA_SCRYPT_P
                salt_pass = secrets.token_bytes(16)
                kek_pass = _derivar_kek(nueva_clave, salt_pass, kdf_n, kdf_r, kdf_p)
                dek_env_pass = _envolver_dek(dek, kek_pass, _AAD_DEK_PASS)

                nuevo_recovery: Optional[str] = None
                salt_rec_b64 = cfg["salt_recovery"]
                dek_env_rec = cfg["dek_envuelta_recovery"]
                if rotar_recovery:
                    nuevo_recovery = generar_codigo_recuperacion()
                    salt_rec = secrets.token_bytes(16)
                    kek_rec = _derivar_kek(
                        normalizar_codigo_recuperacion(nuevo_recovery),
                        salt_rec,
                        kdf_n,
                        kdf_r,
                        kdf_p,
                    )
                    salt_rec_b64 = base64.b64encode(salt_rec).decode("ascii")
                    dek_env_rec = _envolver_dek(dek, kek_rec, _AAD_DEK_RECOVERY)

                cursor.execute(
                    """UPDATE config_boveda
                       SET kdf_n = %s,
                           kdf_r = %s,
                           kdf_p = %s,
                           salt_password = %s,
                           dek_envuelta_password = %s,
                           salt_recovery = %s,
                           dek_envuelta_recovery = %s,
                           clave_version = clave_version + 1,
                           actualizada_en = NOW()
                       WHERE id = 1""",
                    (
                        kdf_n,
                        kdf_r,
                        kdf_p,
                        base64.b64encode(salt_pass).decode("ascii"),
                        dek_env_pass,
                        salt_rec_b64,
                        dek_env_rec,
                    ),
                )
            conn.commit()

        _memoria.invalidar_cache()
        return nuevo_recovery


def desactivar_boveda_sync(secreto: str, usar_recovery: bool = False) -> int:
    """Descifra todos los campos de la BD de vuelta a texto plano y desactiva la bóveda."""
    with bloqueo_distribuido("vetslan_boveda", timeout_segundos=0) as adquirido:
        if not adquirido:
            raise BovedaError("Ya hay una operación de cifrado en curso. Espera a que finalice.")

        registros_descifrados = 0
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM config_boveda WHERE id = 1 FOR UPDATE")
                cfg = cursor.fetchone()
                if not cfg or not cfg.get("activa"):
                    raise BovedaError("La Bóveda de Cifrado Alto ya está desactivada.")

                dek = _desenvolver_dek_desde_fila(cfg, secreto, usar_recovery=usar_recovery)

                # 1) Propietarios (restaurar cedula_normalizada en texto plano evitando colisiones)
                cursor.execute("SELECT id, nombre_completo, cedula, cedula_normalizada, telefono FROM propietarios")
                usadas: set[str] = set()
                for fila in cursor.fetchall():
                    nombre_pl = descifrar_texto_con_dek(fila["nombre_completo"], dek)
                    ced_pl = descifrar_texto_con_dek(fila["cedula"], dek)
                    tel_pl = descifrar_texto_con_dek(fila["telefono"], dek)
                    norm_pl = normalizar_cedula(ced_pl or "")
                    if fila["cedula_normalizada"] and norm_pl and norm_pl not in usadas:
                        ced_norm_final: Optional[str] = norm_pl
                        usadas.add(norm_pl)
                    else:
                        ced_norm_final = None

                    cursor.execute(
                        """UPDATE propietarios
                           SET nombre_completo = %s, cedula = %s, cedula_normalizada = %s, telefono = %s
                           WHERE id = %s""",
                        (nombre_pl, ced_pl, ced_norm_final, tel_pl, fila["id"]),
                    )
                    registros_descifrados += 1

                # 2) Resto de tablas sensibles
                for tabla, campos in TABLAS_CAMPOS_CIFRADOS[1:]:
                    cols_sql = ", ".join(campos)
                    cursor.execute(f"SELECT id, {cols_sql} FROM {tabla}")
                    set_sql = ", ".join(f"{c} = %s" for c in campos)
                    for fila in cursor.fetchall():
                        valores = [descifrar_texto_con_dek(fila[c], dek) for c in campos]
                        valores.append(fila["id"])
                        cursor.execute(f"UPDATE {tabla} SET {set_sql} WHERE id = %s", tuple(valores))
                        registros_descifrados += 1

                cursor.execute(
                    """UPDATE config_boveda
                       SET activa = 0,
                           sellada = 0,
                           salt_password = NULL,
                           dek_envuelta_password = NULL,
                           salt_recovery = NULL,
                           dek_envuelta_recovery = NULL,
                           verificador_dek = NULL,
                           sellada_en = NULL,
                           desbloqueada_en = NULL,
                           actualizada_en = NOW()
                       WHERE id = 1"""
                )
            conn.commit()

        _memoria.limpiar_dek()
        _memoria.invalidar_cache()
        invalidar_cache_resumen()
        return registros_descifrados


# =====================================================================
# RESPALDOS CIFRADOS PORTABLES (.vetenc)
# =====================================================================

def es_respaldo_cifrado(data: bytes) -> bool:
    return bool(data and data.startswith(VETENC_MAGIC))


def cifrar_respaldo_bytes(
    sql_bytes: bytes,
    password: str,
    vault_encrypted_db: bool = False,
) -> bytes:
    """Comprime (zlib) y cifra (AES-256-GCM + scrypt) un volcado SQL en formato .vetenc."""
    validar_fortaleza_clave(password)

    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    kdf_n, kdf_r, kdf_p = BOVEDA_SCRYPT_N, BOVEDA_SCRYPT_R, BOVEDA_SCRYPT_P
    key = _derivar_kek(password, salt, kdf_n, kdf_r, kdf_p)

    meta = {
        "v": 1,
        "alg": "AES-256-GCM",
        "kdf": "scrypt",
        "n": kdf_n,
        "r": kdf_r,
        "p": kdf_p,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "compress": "zlib",
        "vault_encrypted_db": bool(vault_encrypted_db),
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    header_json = json.dumps(meta, separators=(",", ":"), sort_keys=True).encode("utf-8")
    prefijo = VETENC_MAGIC + struct.pack(">I", len(header_json)) + header_json

    comprimido = zlib.compress(sql_bytes, level=6)
    cifrado = AESGCM(key).encrypt(nonce, comprimido, prefijo)
    return prefijo + cifrado


def descifrar_respaldo_bytes(data: bytes, password: str) -> tuple[bytes, dict[str, Any]]:
    """Valida, descifra (AES-256-GCM) y descomprime un respaldo .vetenc."""
    if not data or len(data) < len(VETENC_MAGIC) + 4 + 28:
        raise ValueError("El archivo .vetenc está incompleto o corrupto.")
    if not data.startswith(VETENC_MAGIC):
        raise ValueError("El archivo no tiene una cabecera .vetenc válida de VetsLAN.")
    if not password:
        raise ValueError("Debes ingresar la contraseña del respaldo cifrado (.vetenc).")

    offset = len(VETENC_MAGIC)
    (header_len,) = struct.unpack(">I", data[offset : offset + 4])
    offset += 4
    if header_len <= 2 or header_len > 65536 or offset + header_len >= len(data):
        raise ValueError("Cabecera de archivo .vetenc inválida.")

    header_bytes = data[offset : offset + header_len]
    prefijo = data[: offset + header_len]
    ciphertext = data[offset + header_len :]

    try:
        meta = json.loads(header_bytes.decode("utf-8"))
        kdf_n = int(meta["n"])
        kdf_r = int(meta["r"])
        kdf_p = int(meta["p"])
        salt = base64.b64decode(meta["salt"].encode("ascii"))
        nonce = base64.b64decode(meta["nonce"].encode("ascii"))
    except Exception as exc:
        raise ValueError("Metadatos del respaldo .vetenc dañados o incompatibles.") from exc

    # Límites de seguridad anti-DoS sobre parámetros KDF de archivos subidos
    if (
        kdf_n < 1024
        or kdf_n > (1 << 20)
        or (kdf_n & (kdf_n - 1)) != 0
        or not (1 <= kdf_r <= 32)
        or not (1 <= kdf_p <= 8)
        or len(salt) != 16
        or len(nonce) != 12
    ):
        raise ValueError("Parámetros criptográficos fuera de rango seguro en el archivo .vetenc.")

    key = _derivar_kek(password, salt, kdf_n, kdf_r, kdf_p)
    try:
        comprimido = AESGCM(key).decrypt(nonce, ciphertext, prefijo)
    except InvalidTag as exc:
        raise ValueError("Contraseña incorrecta o archivo .vetenc dañado/alterado.") from exc

    try:
        descompresor = zlib.decompressobj()
        limite_sql = MAX_RESTORE_BYTES * 2
        sql_bytes = descompresor.decompress(comprimido, limite_sql + 1)
        if len(sql_bytes) > limite_sql or descompresor.unconsumed_tail:
            raise ValueError("El contenido descomprimido supera el límite máximo permitido.")
    except zlib.error as exc:
        raise ValueError("No se pudo descomprimir el contenido del respaldo .vetenc.") from exc

    return sql_bytes, meta


def asegurar_directorio_respaldos() -> None:
    os.makedirs(BACKUP_DIR, exist_ok=True)

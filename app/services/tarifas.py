"""Gestión de tarifas en base de datos y caché liviana de dashboard/tarifas."""

from __future__ import annotations

import threading
import time
from datetime import date
from typing import Any, Mapping, Optional

from app.config import RESUMEN_CACHE_TTL_SEGUNDOS, TARIFAS_CACHE_TTL_SEGUNDOS, logger
from app.db import obtener_conexion
from app.services.planes import construir_catalogo_planes, normalizar_tarifas

_cache_lock = threading.Lock()
_tarifas_cache: Optional[dict[str, Any]] = None
_tarifas_cache_ts: float = 0.0

_resumen_cache: Optional[dict[str, Any]] = None
_resumen_cache_fecha: Optional[date] = None
_resumen_cache_ts: float = 0.0


def invalidar_cache_tarifas() -> None:
    global _tarifas_cache, _tarifas_cache_ts
    with _cache_lock:
        _tarifas_cache = None
        _tarifas_cache_ts = 0.0
    invalidar_cache_resumen()


def invalidar_cache_resumen() -> None:
    global _resumen_cache, _resumen_cache_fecha, _resumen_cache_ts
    with _cache_lock:
        _resumen_cache = None
        _resumen_cache_fecha = None
        _resumen_cache_ts = 0.0


def obtener_resumen_cacheado(hoy: date) -> Optional[dict[str, Any]]:
    ahora = time.monotonic()
    with _cache_lock:
        if (
            _resumen_cache is not None
            and _resumen_cache_fecha == hoy
            and (ahora - _resumen_cache_ts) < RESUMEN_CACHE_TTL_SEGUNDOS
        ):
            return _resumen_cache
    return None


def guardar_resumen_cacheado(hoy: date, resumen: dict[str, Any]) -> None:
    global _resumen_cache, _resumen_cache_fecha, _resumen_cache_ts
    with _cache_lock:
        _resumen_cache = resumen
        _resumen_cache_fecha = hoy
        _resumen_cache_ts = time.monotonic()


def obtener_tarifas(forzar_recarga: bool = False) -> dict[str, Any]:
    """Obtiene la configuración vigente de tarifas desde `config_tarifas` con caché TTL."""
    global _tarifas_cache, _tarifas_cache_ts
    ahora = time.monotonic()
    if not forzar_recarga:
        with _cache_lock:
            if _tarifas_cache is not None and (ahora - _tarifas_cache_ts) < TARIFAS_CACHE_TTL_SEGUNDOS:
                return dict(_tarifas_cache)

    fila: Optional[Mapping[str, Any]] = None
    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM config_tarifas WHERE id = 1 LIMIT 1")
                fila = cursor.fetchone()
    except Exception:
        logger.warning("No se pudo leer config_tarifas de BD; usando valores por defecto.")

    normalizadas = normalizar_tarifas(fila)
    with _cache_lock:
        _tarifas_cache = normalizadas
        _tarifas_cache_ts = time.monotonic()
    return dict(normalizadas)


def obtener_catalogo_planes(tarifas: Optional[Mapping[str, Any]] = None) -> dict[str, dict[str, Any]]:
    t = tarifas if tarifas is not None else obtener_tarifas()
    return construir_catalogo_planes(t)


def guardar_tarifas(cursor, valores: Mapping[str, Any], usuario_nombre: str) -> dict[str, Any]:
    """Actualiza la fila singleton de `config_tarifas` y devuelve las tarifas normalizadas."""
    norm = normalizar_tarifas(valores)
    cursor.execute(
        """UPDATE config_tarifas
           SET precio_pago_unico = %s,
               precio_matricula = %s,
               precio_socio_mensual = %s,
               descuento_socio_anual_pct = %s,
               descuento_socio_tienda_pct = %s,
               descuento_anual_cirugia_pct = %s,
               descuento_anual_urgencia_pct = %s,
               dias_cobertura_mensual = %s,
               dias_cobertura_anual = %s,
               dias_tolerancia_anual = %s,
               dias_baja_impago = %s,
               dias_carencia_socio = %s,
               permanencia_minima_meses = %s,
               dia_tolerancia_mes_siguiente = %s,
               actualizado_en = NOW(),
               actualizado_por = %s
           WHERE id = 1""",
        (
            norm["precio_pago_unico"],
            norm["precio_matricula"],
            norm["precio_socio_mensual"],
            norm["descuento_socio_anual_pct"],
            norm["descuento_socio_tienda_pct"],
            norm["descuento_anual_cirugia_pct"],
            norm["descuento_anual_urgencia_pct"],
            norm["dias_cobertura_mensual"],
            norm["dias_cobertura_anual"],
            norm["dias_tolerancia_anual"],
            norm["dias_baja_impago"],
            norm["dias_carencia_socio"],
            norm["permanencia_minima_meses"],
            norm["dia_tolerancia_mes_siguiente"],
            usuario_nombre[:120],
        ),
    )
    return norm

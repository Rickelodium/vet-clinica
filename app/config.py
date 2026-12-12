"""Configuración centralizada y constantes de VetsLAN."""

from __future__ import annotations

import logging
import os
import re
from decimal import Decimal
from pathlib import Path

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("vetslan")

APP_VERSION = "1.5.2"
ASSET_VERSION = "1.5.2"

BASE_DIR = Path(__file__).resolve().parent        # .../app
PROJECT_DIR = BASE_DIR.parent                      # raíz del proyecto
SCHEMA_FILE = PROJECT_DIR / "db" / "schema.sql"
ALEMBIC_INI = PROJECT_DIR / "alembic.ini"

BACKUP_DIR = os.getenv("BACKUP_DIR", "/app/backups")
MAX_RESTORE_BYTES = 50 * 1024 * 1024  # 50 MB máximo para subir archivo .sql o .vetenc
SECRET_KEY_PLACEHOLDER = "clave-temporal-cambiar-en-env"
BOVEDA_PREFIJO = "ENCv1:"
BLIND_INDEX_PREFIJO = "BIv1:"
VETENC_MAGIC = b"VETSENC1"
BOVEDA_MIN_PASSWORD_LEN = 8
BOVEDA_SCRYPT_N = int(os.getenv("VETSLAN_SCRYPT_N", "65536"))
BOVEDA_SCRYPT_R = 8
BOVEDA_SCRYPT_P = 1

# Valores por defecto de tarifas (usados como semilla inicial en `config_tarifas`)
TARIFAS_POR_DEFECTO: dict[str, Decimal | int] = {
    "precio_pago_unico": Decimal("1600.00"),
    "precio_matricula": Decimal("1600.00"),
    "precio_socio_mensual": Decimal("450.00"),
    "descuento_socio_anual_pct": 20,
    "descuento_socio_tienda_pct": 10,
    "descuento_anual_cirugia_pct": 15,
    "descuento_anual_urgencia_pct": 50,
    "dias_cobertura_mensual": 30,
    "dias_cobertura_anual": 365,
    "dias_tolerancia_anual": 15,
    "dias_baja_impago": 60,
    "dias_carencia_socio": 30,
    "permanencia_minima_meses": 6,
    "dia_tolerancia_mes_siguiente": 15,
}

TIPOS_PLAN_OFERTADOS = ("PAGO_UNICO", "SOCIO", "SOCIO_ANUAL_CONTADO")
TIPOS_PLAN_VALIDOS = ("PAGO_UNICO", "SOCIO", "SOCIO_ANUAL_CONTADO", "SOCIO_ANUAL_MENSUAL")
TIPOS_SOCIO = ("SOCIO", "SOCIO_ANUAL_CONTADO", "SOCIO_ANUAL_MENSUAL")
TIPOS_SUMINISTRO_VET = ("Inyección", "Pastillas", "Cirugía", "Urgencia", "Otro")
CATEGORIAS_MOSTRADOR = ("Alimento", "Juguetes", "Accesorios")

NOMBRES_PLAN = {
    "PAGO_UNICO": "Consulta Particular (Sin afiliación)",
    "SOCIO": "Socio Mensual",
    "SOCIO_ANUAL_CONTADO": "Socio Anual Premium (Contado)",
    "SOCIO_ANUAL_MENSUAL": "Socio Anual Mensual (Plan anterior)",
}

SQL_BLOQUEADO_RE = re.compile(
    r"\b(INTO\s+OUTFILE|INTO\s+DUMPFILE|LOAD\s+DATA|LOAD_FILE\s*\(|DROP\s+DATABASE|"
    r"CREATE\s+DATABASE|CREATE\s+USER|ALTER\s+USER|GRANT\s+|REVOKE\s+|SHUTDOWN\b|INSTALL\s+PLUGIN)\b",
    re.IGNORECASE,
)
TABLAS_CLAVE_VETSLAN = ("usuarios", "propietarios", "pacientes")
USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,50}$")
EQUIPO_RE = re.compile(r"^PC-[0-9A-F]{4,8}$")
HORA_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

LOGIN_MAX_INTENTOS_USUARIO = 5
LOGIN_MAX_INTENTOS_IP = 15
LOGIN_VENTANA_SEGUNDOS = 300

DASHBOARD_PER_PAGE = 50
RESUMEN_CACHE_TTL_SEGUNDOS = 15
TARIFAS_CACHE_TTL_SEGUNDOS = 60

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


def obtener_secret_key() -> str:
    clave = os.getenv("SECRET_KEY", "").strip()
    if not clave or clave == SECRET_KEY_PLACEHOLDER:
        raise RuntimeError(
            "SECRET_KEY no está configurada o usa el valor por defecto inseguro. "
            "Define una SECRET_KEY segura en el archivo .env antes de iniciar."
        )
    if len(clave) < 32:
        logger.warning(
            "SECRET_KEY tiene menos de 32 caracteres (%d). "
            "Se recomienda generar una clave de al menos 32 caracteres en .env.",
            len(clave),
        )
    return clave


def https_only_enabled() -> bool:
    return os.getenv("HTTPS_ONLY", "false").lower() == "true"


def docs_enabled() -> bool:
    return os.getenv("ENABLE_DOCS", "false").lower() == "true"


def backup_scheduler_enabled() -> bool:
    return os.getenv("ENABLE_BACKUP_SCHEDULER", "true").lower() == "true"

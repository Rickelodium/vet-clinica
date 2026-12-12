"""VetsLAN v1.5.1: tarifas en BD, cedula normalizada, actualizado_en en caja y login_intentos

Revision ID: 0002_v1_5_1_mejoras_escalabilidad
Revises: 0001_esquema_base_v1_5_0
Create Date: 2026-12-12
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

from app.services.planes import normalizar_cedula

revision = "0002_v1_5_1_mejoras_escalabilidad"
down_revision = "0001_esquema_base_v1_5_0"
branch_labels = None
depends_on = None


def _columna_existe(conn, tabla: str, columna: str) -> bool:
    row = conn.execute(
        text(
            "SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t AND COLUMN_NAME = :c LIMIT 1"
        ),
        {"t": tabla, "c": columna},
    ).fetchone()
    return row is not None


def _indice_existe(conn, tabla: str, indice: str) -> bool:
    row = conn.execute(
        text(
            "SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t AND INDEX_NAME = :i LIMIT 1"
        ),
        {"t": tabla, "i": indice},
    ).fetchone()
    return row is not None


def upgrade() -> None:
    conn = op.get_bind()

    if not _columna_existe(conn, "propietarios", "cedula_normalizada"):
        op.execute("ALTER TABLE propietarios ADD COLUMN cedula_normalizada VARCHAR(20) NULL AFTER cedula")

    pendientes = conn.execute(
        text("SELECT id, cedula FROM propietarios WHERE cedula_normalizada IS NULL OR cedula_normalizada = ''")
    ).fetchall()
    if pendientes:
        existentes = {
            r[0]
            for r in conn.execute(
                text("SELECT cedula_normalizada FROM propietarios WHERE cedula_normalizada IS NOT NULL AND cedula_normalizada != ''")
            ).fetchall()
        }
        for row in pendientes:
            norm = normalizar_cedula(row[1])
            if norm and norm not in existentes:
                conn.execute(
                    text("UPDATE propietarios SET cedula_normalizada = :norm WHERE id = :id"),
                    {"norm": norm, "id": row[0]},
                )
                existentes.add(norm)

    if not _indice_existe(conn, "propietarios", "uq_propietario_cedula_norm"):
        dup = conn.execute(
            text(
                "SELECT cedula_normalizada FROM propietarios "
                "WHERE cedula_normalizada IS NOT NULL AND cedula_normalizada != '' "
                "GROUP BY cedula_normalizada HAVING COUNT(*) > 1 LIMIT 1"
            )
        ).fetchone()
        if not dup:
            op.execute("ALTER TABLE propietarios ADD UNIQUE INDEX uq_propietario_cedula_norm (cedula_normalizada)")

    if not _columna_existe(conn, "suministros_medicamentos", "actualizado_en"):
        op.execute("ALTER TABLE suministros_medicamentos ADD COLUMN actualizado_en DATETIME NULL AFTER fecha_cobro")

    op.execute(
        """CREATE TABLE IF NOT EXISTS config_tarifas (
            id INT PRIMARY KEY DEFAULT 1,
            precio_pago_unico DECIMAL(10,2) NOT NULL DEFAULT 1600.00,
            precio_matricula DECIMAL(10,2) NOT NULL DEFAULT 1600.00,
            precio_socio_mensual DECIMAL(10,2) NOT NULL DEFAULT 450.00,
            descuento_socio_anual_pct INT NOT NULL DEFAULT 20,
            descuento_socio_tienda_pct INT NOT NULL DEFAULT 10,
            descuento_anual_cirugia_pct INT NOT NULL DEFAULT 15,
            descuento_anual_urgencia_pct INT NOT NULL DEFAULT 50,
            dias_cobertura_mensual INT NOT NULL DEFAULT 30,
            dias_cobertura_anual INT NOT NULL DEFAULT 365,
            dias_tolerancia_anual INT NOT NULL DEFAULT 15,
            dias_baja_impago INT NOT NULL DEFAULT 60,
            dias_carencia_socio INT NOT NULL DEFAULT 30,
            permanencia_minima_meses INT NOT NULL DEFAULT 6,
            dia_tolerancia_mes_siguiente INT NOT NULL DEFAULT 15,
            actualizado_en DATETIME NULL,
            actualizado_por VARCHAR(120) NULL
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute(
        """INSERT IGNORE INTO config_tarifas (
            id, precio_pago_unico, precio_matricula, precio_socio_mensual,
            descuento_socio_anual_pct, descuento_socio_tienda_pct,
            descuento_anual_cirugia_pct, descuento_anual_urgencia_pct,
            dias_cobertura_mensual, dias_cobertura_anual, dias_tolerancia_anual,
            dias_baja_impago, dias_carencia_socio, permanencia_minima_meses,
            dia_tolerancia_mes_siguiente
        ) VALUES (1, 1600.00, 1600.00, 450.00, 20, 10, 15, 50, 30, 365, 15, 60, 30, 6, 15)"""
    )

    op.execute(
        """CREATE TABLE IF NOT EXISTS login_intentos (
            id INT AUTO_INCREMENT PRIMARY KEY,
            ip_origen VARCHAR(45) NOT NULL,
            username VARCHAR(50) NOT NULL,
            creado_en DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_login_ip_fecha (ip_origen, creado_en),
            INDEX idx_login_ip_user_fecha (ip_origen, username, creado_en)
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )


def downgrade() -> None:
    conn = op.get_bind()
    op.execute("DROP TABLE IF EXISTS login_intentos")
    op.execute("DROP TABLE IF EXISTS config_tarifas")
    if _columna_existe(conn, "suministros_medicamentos", "actualizado_en"):
        op.execute("ALTER TABLE suministros_medicamentos DROP COLUMN actualizado_en")
    if _indice_existe(conn, "propietarios", "uq_propietario_cedula_norm"):
        op.execute("ALTER TABLE propietarios DROP INDEX uq_propietario_cedula_norm")
    if _columna_existe(conn, "propietarios", "cedula_normalizada"):
        op.execute("ALTER TABLE propietarios DROP COLUMN cedula_normalizada")

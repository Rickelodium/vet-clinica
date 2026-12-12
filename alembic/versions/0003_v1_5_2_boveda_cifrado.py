"""VetsLAN v1.5.2: Bóveda de Cifrado Alto (config_boveda y columnas aptas para AES-256-GCM)

Revision ID: 0003_v1_5_2_boveda_cifrado
Revises: 0002_v1_5_1_mejoras_escalabilidad
Create Date: 2026-12-12
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "0003_v1_5_2_boveda_cifrado"
down_revision = "0002_v1_5_1_mejoras_escalabilidad"
branch_labels = None
depends_on = None


def _info_columna(conn, tabla: str, columna: str) -> tuple[str, int]:
    row = conn.execute(
        text(
            "SELECT DATA_TYPE, COALESCE(CHARACTER_MAXIMUM_LENGTH, 0) "
            "FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t AND COLUMN_NAME = :c LIMIT 1"
        ),
        {"t": tabla, "c": columna},
    ).fetchone()
    if not row:
        return "", 0
    return str(row[0]).lower(), int(row[1] or 0)


def upgrade() -> None:
    conn = op.get_bind()

    op.execute(
        """CREATE TABLE IF NOT EXISTS config_boveda (
            id INT PRIMARY KEY DEFAULT 1,
            activa TINYINT(1) NOT NULL DEFAULT 0,
            sellada TINYINT(1) NOT NULL DEFAULT 0,
            algoritmo VARCHAR(40) NOT NULL DEFAULT 'AES-256-GCM+SCRYPT',
            kdf_n INT NOT NULL DEFAULT 65536,
            kdf_r INT NOT NULL DEFAULT 8,
            kdf_p INT NOT NULL DEFAULT 1,
            salt_password VARCHAR(64) NULL,
            dek_envuelta_password TEXT NULL,
            salt_recovery VARCHAR(64) NULL,
            dek_envuelta_recovery TEXT NULL,
            verificador_dek VARCHAR(128) NULL,
            clave_version INT NOT NULL DEFAULT 0,
            activada_en DATETIME NULL,
            activada_por VARCHAR(120) NULL,
            sellada_en DATETIME NULL,
            desbloqueada_en DATETIME NULL,
            actualizada_en DATETIME NULL
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute("INSERT IGNORE INTO config_boveda (id, activa, sellada) VALUES (1, 0, 0)")

    # Ampliar columnas sensibles para almacenar ciphertexts ENCv1:... y blind indexes BIv1:...
    ampliaciones = [
        ("propietarios", "nombre_completo", "text", 0, "ALTER TABLE propietarios MODIFY COLUMN nombre_completo TEXT NOT NULL"),
        ("propietarios", "cedula", "varchar", 255, "ALTER TABLE propietarios MODIFY COLUMN cedula VARCHAR(255) NOT NULL"),
        ("propietarios", "cedula_normalizada", "varchar", 80, "ALTER TABLE propietarios MODIFY COLUMN cedula_normalizada VARCHAR(80) NULL"),
        ("propietarios", "telefono", "varchar", 255, "ALTER TABLE propietarios MODIFY COLUMN telefono VARCHAR(255) NOT NULL"),
        ("pacientes", "nombre", "varchar", 512, "ALTER TABLE pacientes MODIFY COLUMN nombre VARCHAR(512) NOT NULL"),
        ("pacientes", "especie", "varchar", 255, "ALTER TABLE pacientes MODIFY COLUMN especie VARCHAR(255) NOT NULL"),
        ("pacientes", "raza", "varchar", 512, "ALTER TABLE pacientes MODIFY COLUMN raza VARCHAR(512) DEFAULT 'Mestizo'"),
        ("pacientes", "alergias_notas", "text", 0, "ALTER TABLE pacientes MODIFY COLUMN alergias_notas TEXT NULL"),
        ("historias_clinicas", "motivo", "text", 0, "ALTER TABLE historias_clinicas MODIFY COLUMN motivo TEXT NOT NULL"),
        ("historias_clinicas", "diagnostico", "mediumtext", 0, "ALTER TABLE historias_clinicas MODIFY COLUMN diagnostico MEDIUMTEXT NOT NULL"),
        ("historias_clinicas", "tratamiento", "mediumtext", 0, "ALTER TABLE historias_clinicas MODIFY COLUMN tratamiento MEDIUMTEXT NOT NULL"),
        ("historias_clinicas", "alimento_racion", "text", 0, "ALTER TABLE historias_clinicas MODIFY COLUMN alimento_racion TEXT NULL"),
        ("suministros_medicamentos", "medicamento", "text", 0, "ALTER TABLE suministros_medicamentos MODIFY COLUMN medicamento TEXT NOT NULL"),
        ("suministros_medicamentos", "cantidad", "varchar", 512, "ALTER TABLE suministros_medicamentos MODIFY COLUMN cantidad VARCHAR(512) NOT NULL"),
        ("pagos_planes", "detalle", "text", 0, "ALTER TABLE pagos_planes MODIFY COLUMN detalle TEXT NULL"),
        ("auditoria_logs", "detalle", "mediumtext", 0, "ALTER TABLE auditoria_logs MODIFY COLUMN detalle MEDIUMTEXT NOT NULL"),
    ]

    for tabla, col, tipo_obj, min_len, ddl in ampliaciones:
        tipo_actual, len_actual = _info_columna(conn, tabla, col)
        if not tipo_actual:
            continue
        if tipo_obj == "mediumtext" and tipo_actual != "mediumtext":
            op.execute(ddl)
        elif tipo_obj == "text" and tipo_actual not in ("text", "mediumtext", "longtext"):
            op.execute(ddl)
        elif tipo_obj == "varchar" and (tipo_actual == "varchar" and len_actual < min_len):
            op.execute(ddl)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS config_boveda")

"""Esquema base VetsLAN v1.5.0

Revision ID: 0001_esquema_base_v1_5_0
Revises:
Create Date: 2026-12-09
"""

from __future__ import annotations

from alembic import op

revision = "0001_esquema_base_v1_5_0"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """CREATE TABLE IF NOT EXISTS usuarios (
            id INT AUTO_INCREMENT PRIMARY KEY,
            username VARCHAR(50) NOT NULL UNIQUE,
            password_hash VARCHAR(255) NOT NULL,
            nombre_completo VARCHAR(120) NOT NULL,
            rol VARCHAR(20) NOT NULL,
            activo TINYINT(1) NOT NULL DEFAULT 1,
            debe_cambiar_password TINYINT(1) NOT NULL DEFAULT 0,
            creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS propietarios (
            id INT AUTO_INCREMENT PRIMARY KEY,
            nombre_completo VARCHAR(120) NOT NULL,
            cedula VARCHAR(20) NOT NULL,
            telefono VARCHAR(30) NOT NULL,
            tipo_cliente VARCHAR(30) NOT NULL DEFAULT 'PAGO_UNICO',
            fecha_ultimo_pago DATE NOT NULL,
            fecha_alta_socio DATE NULL,
            sin_carencia TINYINT(1) NOT NULL DEFAULT 0,
            creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_tipo_cliente (tipo_cliente),
            INDEX idx_propietario_cedula (cedula),
            INDEX idx_fecha_ultimo_pago (fecha_ultimo_pago)
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS pacientes (
            id INT AUTO_INCREMENT PRIMARY KEY,
            propietario_id INT NOT NULL,
            nombre VARCHAR(80) NOT NULL,
            especie VARCHAR(50) NOT NULL,
            raza VARCHAR(80) DEFAULT 'Mestizo',
            alergias_notas VARCHAR(255) DEFAULT '',
            creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (propietario_id) REFERENCES propietarios(id) ON DELETE RESTRICT,
            INDEX idx_paciente_nombre (nombre)
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS historias_clinicas (
            id INT AUTO_INCREMENT PRIMARY KEY,
            paciente_id INT NOT NULL,
            fecha_consulta DATE NOT NULL,
            motivo VARCHAR(200) NOT NULL,
            diagnostico TEXT NOT NULL,
            tratamiento TEXT NOT NULL,
            peso_kg DECIMAL(5,2) NULL,
            alimento_racion VARCHAR(255) NULL,
            veterinario_nombre VARCHAR(120) NOT NULL DEFAULT 'Veterinario',
            creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (paciente_id) REFERENCES pacientes(id) ON DELETE RESTRICT,
            INDEX idx_historia_fecha (paciente_id, fecha_consulta)
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS suministros_medicamentos (
            id INT AUTO_INCREMENT PRIMARY KEY,
            paciente_id INT NOT NULL,
            tipo VARCHAR(30) NOT NULL,
            medicamento VARCHAR(150) NOT NULL,
            cantidad VARCHAR(80) NOT NULL,
            veterinario_nombre VARCHAR(120) NOT NULL,
            fecha_suministro DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            estado VARCHAR(20) NOT NULL DEFAULT 'PENDIENTE',
            origen VARCHAR(20) NOT NULL DEFAULT 'CONSULTORIO',
            precio_lista DECIMAL(10,2) NULL,
            descuento_pct INT NOT NULL DEFAULT 0,
            descuento_monto DECIMAL(10,2) NOT NULL DEFAULT 0.00,
            monto DECIMAL(10,2) NULL,
            fecha_cobro DATETIME NULL,
            cobrado_por VARCHAR(120) NULL,
            FOREIGN KEY (paciente_id) REFERENCES pacientes(id) ON DELETE RESTRICT,
            INDEX idx_paciente_estado (paciente_id, estado),
            INDEX idx_paciente_estado_fecha (paciente_id, estado, fecha_suministro)
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS pagos_planes (
            id INT AUTO_INCREMENT PRIMARY KEY,
            propietario_id INT NOT NULL,
            paciente_id INT NULL,
            tipo_movimiento VARCHAR(30) NOT NULL,
            tipo_cliente VARCHAR(30) NOT NULL,
            cuotas_deuda INT NOT NULL DEFAULT 0,
            monto_deuda DECIMAL(10,2) NOT NULL DEFAULT 0.00,
            monto_plan DECIMAL(10,2) NOT NULL DEFAULT 0.00,
            descuento_pct INT NOT NULL DEFAULT 0,
            descuento_monto DECIMAL(10,2) NOT NULL DEFAULT 0.00,
            monto_total DECIMAL(10,2) NOT NULL,
            fecha_pago DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            cobrado_por VARCHAR(120) NOT NULL,
            detalle VARCHAR(255) NOT NULL DEFAULT '',
            FOREIGN KEY (propietario_id) REFERENCES propietarios(id) ON DELETE RESTRICT,
            INDEX idx_pagos_prop_fecha (propietario_id, fecha_pago)
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS auditoria_logs (
            id INT AUTO_INCREMENT PRIMARY KEY,
            fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            usuario VARCHAR(150) NOT NULL,
            rol VARCHAR(20) NOT NULL,
            accion VARCHAR(60) NOT NULL,
            detalle TEXT NOT NULL,
            ip_origen VARCHAR(45) NULL,
            equipo VARCHAR(120) NULL,
            INDEX idx_fecha (fecha),
            INDEX idx_accion (accion)
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute(
        """CREATE TABLE IF NOT EXISTS config_respaldos (
            id INT PRIMARY KEY DEFAULT 1,
            activo TINYINT(1) NOT NULL DEFAULT 0,
            frecuencia VARCHAR(20) NOT NULL DEFAULT 'DIARIO',
            fecha_programada DATE NULL,
            hora_programada VARCHAR(5) NOT NULL DEFAULT '23:00',
            ultimo_respaldo DATETIME NULL
        ) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""
    )
    op.execute(
        "INSERT IGNORE INTO config_respaldos (id, activo, frecuencia, hora_programada) VALUES (1, 0, 'DIARIO', '23:00')"
    )


def downgrade() -> None:
    pass

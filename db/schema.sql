-- Esquema base del sistema VetsLAN (v1.5.2).
-- Idempotente: se aplica al crear el volumen y tambien en cada arranque de
-- la aplicacion junto con las migraciones versionadas de Alembic.

CREATE TABLE IF NOT EXISTS usuarios (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    nombre_completo VARCHAR(120) NOT NULL,
    rol VARCHAR(20) NOT NULL,
    activo TINYINT(1) NOT NULL DEFAULT 1,
    debe_cambiar_password TINYINT(1) NOT NULL DEFAULT 0,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS propietarios (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nombre_completo TEXT NOT NULL,
    cedula VARCHAR(255) NOT NULL,
    cedula_normalizada VARCHAR(80) NULL,
    telefono VARCHAR(255) NOT NULL,
    tipo_cliente VARCHAR(30) NOT NULL DEFAULT 'PAGO_UNICO',
    fecha_ultimo_pago DATE NOT NULL,
    fecha_alta_socio DATE NULL,
    sin_carencia TINYINT(1) NOT NULL DEFAULT 0,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_tipo_cliente (tipo_cliente),
    INDEX idx_propietario_cedula (cedula(191)),
    UNIQUE INDEX uq_propietario_cedula_norm (cedula_normalizada),
    INDEX idx_fecha_ultimo_pago (fecha_ultimo_pago)
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS pacientes (
    id INT AUTO_INCREMENT PRIMARY KEY,
    propietario_id INT NOT NULL,
    nombre VARCHAR(512) NOT NULL,
    especie VARCHAR(255) NOT NULL,
    raza VARCHAR(512) DEFAULT 'Mestizo',
    alergias_notas TEXT NULL,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (propietario_id) REFERENCES propietarios(id) ON DELETE RESTRICT,
    INDEX idx_paciente_nombre (nombre(191))
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS historias_clinicas (
    id INT AUTO_INCREMENT PRIMARY KEY,
    paciente_id INT NOT NULL,
    fecha_consulta DATE NOT NULL,
    motivo TEXT NOT NULL,
    diagnostico MEDIUMTEXT NOT NULL,
    tratamiento MEDIUMTEXT NOT NULL,
    peso_kg DECIMAL(5,2) NULL,
    alimento_racion TEXT NULL,
    veterinario_nombre VARCHAR(120) NOT NULL DEFAULT 'Veterinario',
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (paciente_id) REFERENCES pacientes(id) ON DELETE RESTRICT,
    INDEX idx_historia_fecha (paciente_id, fecha_consulta)
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS suministros_medicamentos (
    id INT AUTO_INCREMENT PRIMARY KEY,
    paciente_id INT NOT NULL,
    tipo VARCHAR(30) NOT NULL,
    medicamento TEXT NOT NULL,
    cantidad VARCHAR(512) NOT NULL,
    veterinario_nombre VARCHAR(120) NOT NULL,
    fecha_suministro DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    estado VARCHAR(20) NOT NULL DEFAULT 'PENDIENTE',
    origen VARCHAR(20) NOT NULL DEFAULT 'CONSULTORIO',
    precio_lista DECIMAL(10,2) NULL,
    descuento_pct INT NOT NULL DEFAULT 0,
    descuento_monto DECIMAL(10,2) NOT NULL DEFAULT 0.00,
    monto DECIMAL(10,2) NULL,
    fecha_cobro DATETIME NULL,
    actualizado_en DATETIME NULL,
    cobrado_por VARCHAR(120) NULL,
    FOREIGN KEY (paciente_id) REFERENCES pacientes(id) ON DELETE RESTRICT,
    INDEX idx_paciente_estado (paciente_id, estado),
    INDEX idx_paciente_estado_fecha (paciente_id, estado, fecha_suministro)
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS pagos_planes (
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
    detalle TEXT NULL,
    FOREIGN KEY (propietario_id) REFERENCES propietarios(id) ON DELETE RESTRICT,
    INDEX idx_pagos_prop_fecha (propietario_id, fecha_pago)
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS auditoria_logs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    usuario VARCHAR(150) NOT NULL,
    rol VARCHAR(20) NOT NULL,
    accion VARCHAR(60) NOT NULL,
    detalle MEDIUMTEXT NOT NULL,
    ip_origen VARCHAR(45) NULL,
    equipo VARCHAR(120) NULL,
    INDEX idx_fecha (fecha),
    INDEX idx_accion (accion)
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS config_respaldos (
    id INT PRIMARY KEY DEFAULT 1,
    activo TINYINT(1) NOT NULL DEFAULT 0,
    frecuencia VARCHAR(20) NOT NULL DEFAULT 'DIARIO',
    fecha_programada DATE NULL,
    hora_programada VARCHAR(5) NOT NULL DEFAULT '23:00',
    ultimo_respaldo DATETIME NULL
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

INSERT IGNORE INTO config_respaldos (id, activo, frecuencia, hora_programada)
VALUES (1, 0, 'DIARIO', '23:00');

CREATE TABLE IF NOT EXISTS config_tarifas (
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
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

INSERT IGNORE INTO config_tarifas (
    id, precio_pago_unico, precio_matricula, precio_socio_mensual,
    descuento_socio_anual_pct, descuento_socio_tienda_pct,
    descuento_anual_cirugia_pct, descuento_anual_urgencia_pct,
    dias_cobertura_mensual, dias_cobertura_anual, dias_tolerancia_anual,
    dias_baja_impago, dias_carencia_socio, permanencia_minima_meses,
    dia_tolerancia_mes_siguiente
) VALUES (1, 1600.00, 1600.00, 450.00, 20, 10, 15, 50, 30, 365, 15, 60, 30, 6, 15);

CREATE TABLE IF NOT EXISTS login_intentos (
    id INT AUTO_INCREMENT PRIMARY KEY,
    ip_origen VARCHAR(45) NOT NULL,
    username VARCHAR(50) NOT NULL,
    creado_en DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_login_ip_fecha (ip_origen, creado_en),
    INDEX idx_login_ip_user_fecha (ip_origen, username, creado_en)
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS config_boveda (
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
) ENGINE=InnoDB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

INSERT IGNORE INTO config_boveda (id, activa, sellada) VALUES (1, 0, 0);

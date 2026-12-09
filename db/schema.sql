-- Esquema base del sistema VetsLAN.
-- Idempotente: se ejecuta en la creación del volumen y también en cada
-- arranque de la aplicación, de modo que la app nunca depende de que este
-- script se haya aplicado antes.

CREATE TABLE IF NOT EXISTS usuarios (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    nombre_completo VARCHAR(120) NOT NULL,
    rol VARCHAR(20) NOT NULL,
    activo TINYINT(1) NOT NULL DEFAULT 1,
    debe_cambiar_password TINYINT(1) NOT NULL DEFAULT 0,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS propietarios (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nombre_completo VARCHAR(120) NOT NULL,
    cedula VARCHAR(20) NOT NULL,
    telefono VARCHAR(30) NOT NULL,
    tipo_cliente ENUM('SOCIO', 'PAGO_UNICO') NOT NULL DEFAULT 'PAGO_UNICO',
    fecha_ultimo_pago DATE NOT NULL,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_tipo_cliente (tipo_cliente),
    INDEX idx_propietario_cedula (cedula)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS pacientes (
    id INT AUTO_INCREMENT PRIMARY KEY,
    propietario_id INT NOT NULL,
    nombre VARCHAR(80) NOT NULL,
    especie VARCHAR(50) NOT NULL,
    raza VARCHAR(80) DEFAULT 'Mestizo',
    alergias_notas VARCHAR(255) DEFAULT '',
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (propietario_id) REFERENCES propietarios(id) ON DELETE RESTRICT,
    INDEX idx_paciente_nombre (nombre)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS historias_clinicas (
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
) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

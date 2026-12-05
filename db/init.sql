CREATE TABLE IF NOT EXISTS usuarios (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    nombre_completo VARCHAR(120) NOT NULL,
    rol ENUM('ADMIN', 'VET') NOT NULL,
    activo TINYINT(1) NOT NULL DEFAULT 1,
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
    veterinario_nombre VARCHAR(120) NOT NULL DEFAULT 'Veterinario',
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (paciente_id) REFERENCES pacientes(id) ON DELETE RESTRICT,
    INDEX idx_historia_fecha (paciente_id, fecha_consulta)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- Datos de prueba
INSERT INTO propietarios (nombre_completo, cedula, telefono, tipo_cliente, fecha_ultimo_pago)
VALUES ('María Gómez', '3.456.789-1', '099123456', 'SOCIO', DATE_SUB(CURDATE(), INTERVAL 10 DAY));

INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas)
VALUES (1, 'Luna', 'Perro', 'Labrador', 'Alergia a penicilina');

INSERT INTO historias_clinicas (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg, veterinario_nombre)
VALUES (1, DATE_SUB(CURDATE(), INTERVAL 2 MONTH), 'Control anual y vacunas', 'Sana', 'Vacuna séxtuple + desparasitación', 26.50, 'Dra. Ana Pérez');

INSERT INTO historias_clinicas (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg, veterinario_nombre)
VALUES (1, DATE_SUB(CURDATE(), INTERVAL 6 YEAR), 'Cachorra - primera consulta', 'Otitis leve', 'Gotas óticas por 7 días', 8.20, 'Dra. Ana Pérez');

INSERT INTO propietarios (nombre_completo, cedula, telefono, tipo_cliente, fecha_ultimo_pago)
VALUES ('Carlos Ruiz', '4.123.456-7', '098654321', 'PAGO_UNICO', DATE_SUB(CURDATE(), INTERVAL 5 DAY));

INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas)
VALUES (2, 'Michi', 'Gato', 'Siamés', '');
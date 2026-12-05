CREATE TABLE IF NOT EXISTS propietarios (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nombre_completo VARCHAR(120) NOT NULL,
    telefono VARCHAR(30) NOT NULL,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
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
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (paciente_id) REFERENCES pacientes(id) ON DELETE RESTRICT,
    INDEX idx_historia_fecha (paciente_id, fecha_consulta)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- Datos iniciales de prueba
INSERT INTO propietarios (nombre_completo, telefono) VALUES ('María Gómez', '099123456');
INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas)
VALUES (1, 'Luna', 'Perro', 'Labrador', 'Alergia a penicilina');

-- Consulta dentro de los últimos 5 años (se muestra por defecto)
INSERT INTO historias_clinicas (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg)
VALUES (1, DATE_SUB(CURDATE(), INTERVAL 2 MONTH), 'Control anual y vacunas', 'Sana', 'Vacuna séxtuple + desparasitación', 26.50);

-- Consulta de hace 6 años (oculta por defecto, accesible en histórico)
INSERT INTO historias_clinicas (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg)
VALUES (1, DATE_SUB(CURDATE(), INTERVAL 6 YEAR), 'Cachorra - primera consulta', 'Otitis leve', 'Gotas óticas por 7 días', 8.20);
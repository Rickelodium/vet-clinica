-- Datos de demostracion del sistema VetsLAN.
-- Idempotente: se puede reejecutar sin duplicar registros. Los propietarios
-- se localizan por cedula normalizada en lugar de depender de ids fijos.

INSERT INTO propietarios (nombre_completo, cedula, cedula_normalizada, telefono, tipo_cliente, fecha_ultimo_pago, fecha_alta_socio, sin_carencia)
SELECT 'María Gómez', '3.456.789-1', '34567891', '099123456', 'SOCIO', DATE_SUB(CURDATE(), INTERVAL 10 DAY), DATE_SUB(CURDATE(), INTERVAL 90 DAY), 1
WHERE NOT EXISTS (SELECT 1 FROM propietarios WHERE cedula_normalizada = '34567891' OR cedula = '3.456.789-1');

INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas)
SELECT pr.id, 'Luna', 'Perro', 'Labrador', 'Alergia a penicilina'
FROM propietarios pr
WHERE (pr.cedula_normalizada = '34567891' OR pr.cedula = '3.456.789-1')
  AND NOT EXISTS (
      SELECT 1 FROM pacientes p WHERE p.nombre = 'Luna' AND p.propietario_id = pr.id
  );

INSERT INTO historias_clinicas (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg, veterinario_nombre)
SELECT p.id, DATE_SUB(CURDATE(), INTERVAL 2 MONTH), 'Control anual y vacunas', 'Sana', 'Vacuna séxtuple + desparasitación', 26.50, 'Dra. Ana Pérez'
FROM pacientes p
JOIN propietarios pr ON pr.id = p.propietario_id
WHERE (pr.cedula_normalizada = '34567891' OR pr.cedula = '3.456.789-1') AND p.nombre = 'Luna'
  AND NOT EXISTS (
      SELECT 1 FROM historias_clinicas h
      WHERE h.paciente_id = p.id AND h.fecha_consulta = DATE_SUB(CURDATE(), INTERVAL 2 MONTH)
  );

INSERT INTO historias_clinicas (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg, veterinario_nombre)
SELECT p.id, DATE_SUB(CURDATE(), INTERVAL 6 YEAR), 'Cachorra - primera consulta', 'Otitis leve', 'Gotas óticas por 7 días', 8.20, 'Dra. Ana Pérez'
FROM pacientes p
JOIN propietarios pr ON pr.id = p.propietario_id
WHERE (pr.cedula_normalizada = '34567891' OR pr.cedula = '3.456.789-1') AND p.nombre = 'Luna'
  AND NOT EXISTS (
      SELECT 1 FROM historias_clinicas h
      WHERE h.paciente_id = p.id AND h.fecha_consulta = DATE_SUB(CURDATE(), INTERVAL 6 YEAR)
  );

INSERT INTO propietarios (nombre_completo, cedula, cedula_normalizada, telefono, tipo_cliente, fecha_ultimo_pago)
SELECT 'Carlos Ruiz', '4.123.456-7', '41234567', '098654321', 'PAGO_UNICO', DATE_SUB(CURDATE(), INTERVAL 5 DAY)
WHERE NOT EXISTS (SELECT 1 FROM propietarios WHERE cedula_normalizada = '41234567' OR cedula = '4.123.456-7');

INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas)
SELECT pr.id, 'Michi', 'Gato', 'Siamés', ''
FROM propietarios pr
WHERE (pr.cedula_normalizada = '41234567' OR pr.cedula = '4.123.456-7')
  AND NOT EXISTS (
      SELECT 1 FROM pacientes p WHERE p.nombre = 'Michi' AND p.propietario_id = pr.id
  );

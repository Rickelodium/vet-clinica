# 🐾 Sistema de Gestión para Clínica Veterinaria (VetsLAN)

<p align="center">
  <b>Software libre, seguro y autohospedado para la gestión integral de clínicas veterinarias en red local.</b>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/FastAPI-0.100%2B-005571?style=flat-square&logo=fastapi" alt="FastAPI">
  <img src="https://img.shields.io/badge/MariaDB-11-003545?style=flat-square&logo=mariadb" alt="MariaDB">
  <img src="https://img.shields.io/badge/Docker-Containerized-2496ED?style=flat-square&logo=docker" alt="Docker">
  <img src="https://img.shields.io/badge/Nginx-Reverse%20Proxy-009639?style=flat-square&logo=nginx" alt="Nginx">
  <img src="https://img.shields.io/badge/Licencia-GNU%20AGPLv3-blue.svg?style=flat-square" alt="Licencia AGPLv3">
</p>

---

## 🎯 ¿Qué es VetsLAN?

VetsLAN es una aplicación web dockerizada diseñada para operar en la **red local (LAN)** de una clínica veterinaria mediante un proxy inverso con **Nginx** (puerto 80). Permite que consultorios y recepción trabajen en simultáneo desde cualquier navegador sin depender de internet ni pagar licencias comerciales, manteniendo una separación estricta entre la información médica, la caja y la administración del sistema.

---

## 🔐 Seguridad, Roles y Control de Acceso

El sistema utiliza contraseñas cifradas con **bcrypt**, sesiones seguras, cabeceras HTTP de protección y cambio obligatorio de contraseña en el primer ingreso o tras un reseteo. El acceso está dividido en **3 perfiles cerrados**:

| Rol | Perfil | Permisos Clave | Restricciones |
| :--- | :--- | :--- | :--- |
| **`SUPERADMIN`** | Dueño / Sistemas | Creación de usuarios, cambio de roles, reseteo de claves con contraseña temporal y acceso exclusivo al **Registro de Auditoría**. | No interviene en caja ni accede a historias clínicas. |
| **`ADMIN`** | Recepción / Caja | Altas y edición de propietarios/mascotas, control de planes (Socio Mensual / Pago Único), cobro de medicamentos, corrección de montos y registro de devoluciones. | **No ve** diagnósticos, alertas médicas ni historias clínicas. |
| **`VET`** | Médico Veterinario | Historias clínicas (vista de 5 años + archivo histórico), edición de evoluciones, impresión legal (Ley N° 18.471), alertas médicas y suministro de medicamentos. | **No ve** precios, montos cobrados ni estados de cuenta. |

---

## 🛡️ Panel de SUPERADMIN y Auditoría Inmutable

### Gestión de Usuarios
* **Cuentas individuales:** El `SUPERADMIN` crea cuentas personales para cada recepcionista (`ADMIN`) y médico (`VET`), asegurando que cada acción quede firmada por la persona real.
* **Cambio de rol y recuperación:** Permite reasignar roles y generar claves temporales aleatorias (`vet-xxxxxx`) que obligan al usuario a definir una nueva contraseña al iniciar sesión.

### Registro de Auditoría (`/admin/auditoria`)
* **Acceso exclusivo:** Bloqueado con error `403` para cualquier rol distinto a `SUPERADMIN`.
* **Trazabilidad completa:** Registra automáticamente cada inicio de sesión (`LOGIN`), alta y edición de pacientes, renovaciones de plan, evoluciones clínicas, suministros, ediciones, cobros, correcciones de montos, devoluciones y cambios de usuarios.
* **Datos registrados:** Fecha y hora exacta, usuario, rol, tipo de acción, detalle completo (incluyendo montos anteriores y nuevos en correcciones) y **dirección IP de origen** en la red local.
* **Búsqueda y filtros:** Permite filtrar los movimientos por tipo de acción, usuario, detalle o IP.

---

## 💊 Flujo de Medicamentos, Edición y Devoluciones

El circuito entre consultorio y mostrador funciona directamente desde la ficha de cada paciente:

1. **Suministro (`VET`):** El veterinario carga el tipo (*Inyección*, *Pastillas*, *Otro*), el nombre del medicamento/insumo y la cantidad/dosis. Mientras el ítem siga `PENDIENTE` en caja, el médico puede **editarlo o eliminarlo** si cometió un error.
2. **Cobro en caja (`ADMIN`):** En la ficha del paciente aparecen los medicamentos pendientes cargados por el médico. El administrativo ingresa el monto y registra el cobro.
3. **Corrección de precios (`ADMIN`):** Si hubo un error al ingresar el importe de un medicamento ya cobrado, el administrativo puede **corregir el monto** directamente en el historial; el cambio queda asentado con el monto anterior y el nuevo en la auditoría.
4. **Devoluciones (`ADMIN`):** Los cobros nunca se borran. Si corresponde reintegrar dinero al cliente, el botón **Devolver** cambia el estado del registro a `DEVUELTO` (con confirmación previa), bloquea futuras ediciones y deja constancia en caja y en el registro de auditoría.
5. **Edición de fichas:** El `ADMIN` puede corregir datos de filiación (nombre, C.I., teléfono, especie, raza) y el `VET` puede corregir evoluciones clínicas ya cargadas.

---

## 🚀 Requisitos Previos

* Computadora o servidor local con **Docker** y **Docker Compose** instalados.

---

## 🛠️ Instalación en 3 Pasos

1. **Clona el repositorio:**
   ```bash
   git clone [https://github.com/Rickelodium/vet-clinica.git](https://github.com/Rickelodium/vet-clinica.git)
   cd vet-clinica
   ```

2. **Crea el archivo de configuración `.env`:**
   Al mismo nivel que `docker-compose.yml`, crea un archivo llamado exactamente `.env` con tus credenciales:
   ```env
   DB_HOST=db
   DB_NAME=veterinaria
   DB_USER=vet_user
   DB_PASSWORD=tu_contraseña_segura
   DB_ROOT_PASSWORD=otra_contraseña_segura_para_root
   SECRET_KEY=una-clave-larga-y-secreta-para-las-sesiones
   ```

3. **Levanta el sistema con Docker:**
   ```bash
   docker compose up --build -d
   ```

---

## 💡 Primer Ingreso

1. Abre el navegador en **`http://localhost/login`** (o desde otra PC de la clínica usando `http://<IP-del-servidor>/login`).
2. Inicia sesión con la cuenta inicial de `SUPERADMIN`:
   * **Usuario:** `admin`
   * **Contraseña:** `admin`
3. Cambia la contraseña obligatoria y crea las cuentas individuales para el equipo (`ADMIN` y `VET`).

---

## 🔄 Mantenimiento y Actualizaciones Seguras

Los datos de la clínica se almacenan en un volumen persistente de Docker (`vet_db_data`). Para actualizar sin perder información:

1. **Respaldo preventivo de la base de datos:**
   ```bash
   docker compose exec db mariadb-dump -u root -p veterinaria > respaldo_clinica.sql
   ```
2. **Actualización y reconstrucción:**
   ```bash
   git pull origin main
   docker compose up --build -d
   ```

> [!CAUTION]
> **ADVERTENCIA CRÍTICA:** Nunca ejecutes `docker compose down -v`. La bandera `-v` elimina el volumen de MariaDB y borrará permanentemente todos los registros de la clínica.

---

## Licencia

Este proyecto está distribuido bajo la licencia **GNU AGPLv3**. Cualquier clínica puede descargarlo, instalarlo y usarlo de forma totalmente gratuita. Si alguien modifica el código para ofrecerlo como servicio a terceros, está obligado a mantener esas mejoras libres y abiertas bajo la misma licencia.

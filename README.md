# 🐾 Sistema de Gestión para Clínica Veterinaria (VetsLAN)

<p align="center">
  <b>Software libre, seguro y autohospedado para la gestión integral de clínicas veterinarias en red local.</b>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Versi%C3%B3n-1.3.5-1b4965?style=flat-square" alt="Versión 1.3.5">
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

## ✨ Novedades de la versión v1.3.5 (Respaldos de Base de Datos y Calendario)

* **Respaldo manual inmediato (`SUPERADMIN`):** Nuevo panel **Respaldos BD** con botón de descarga directa para generar y bajar una copia completa de la base de datos en formato `.sql` en cualquier momento.
* **Respaldos automáticos por almanaque (Schedule):** Permite programar copias de seguridad automáticas eligiendo **fecha específica**, **diario**, **semanal** o **mensual** y la hora exacta de ejecución, sin intervención manual.
* **Almacenamiento local y descargas:** Los respaldos automáticos se guardan en la carpeta local `backups/` (excluida de Git en `.gitignore`) y pueden descargarse directamente desde el panel de `SUPERADMIN`.
* **Trazabilidad en auditoría:** Tanto las descargas manuales (`DESCARGAR_RESPALDO`), los cambios de programación (`CONFIG_RESPALDO`) como las ejecuciones automáticas (`RESPALDO_AUTO`) quedan registrados en el log de auditoría.

---

## ✨ Novedades de la versión v1.3.4 (Mejoras visuales y confort ocular)

* **Modo oscuro global para cuidar la vista:** Interfaz rediseñada con tonos oscuros suaves en todas las pantallas para reducir la fatiga visual durante jornadas largas en consultorio y mostrador.
* **Impresión inteligente en papel:** Al imprimir historias clínicas, el sistema cambia automáticamente a fondo blanco y texto negro para ahorrar tinta/tóner y mantener la legibilidad legal.
* **Portada animada en `SUPERADMIN`:** Fondo oscuro con siluetas animadas sutiles en el panel de administración de usuarios.
* **Estilos centralizados:** Hoja de estilos unificada en `app/static/style.css` servida desde FastAPI para un mantenimiento más limpio y mayor velocidad de carga.

* **Historia clínica optimizada:** La sección **Nueva Evolución Clínica** se ubica ahora por encima del suministro de medicamentos para seguir el flujo natural de consulta.
* **Registro de Alimento / Ración:** Nuevo campo opcional en cada evolución clínica (visible en ficha, editable e incluido en la impresión).
* **Suministro múltiple de medicamentos:** El veterinario puede cargar hasta **5 medicamentos o insumos** en una misma consulta, manteniendo la edición o eliminación individual mientras sigan pendientes en caja.
* **Edición de nombres en `SUPERADMIN`:** Posibilidad de corregir el nombre completo de cualquier usuario registrado, dejando constancia del cambio (`EDITAR_NOMBRE`) en la auditoría.
* **Identificación de Equipo / PC en Auditoría:** Cada puesto de la red local recibe un identificador persistente (`PC-XXXX (SO / Navegador)`) para distinguir exactamente desde qué computadora se realizó cada operación, incluso detrás del NAT de Docker.
* **Respaldos locales protegidos:** `.gitignore` configurado para excluir automáticamente los volcados `.sql` locales y evitar subidas accidentales de datos privados.

---

## 🔐 Seguridad, Roles y Control de Acceso

El sistema utiliza contraseñas cifradas con **bcrypt**, sesiones seguras, cabeceras HTTP de protección y cambio obligatorio de contraseña en el primer ingreso o tras un reseteo. El acceso está dividido en **3 perfiles cerrados**:

| Rol | Perfil | Permisos Clave | Restricciones |
| :--- | :--- | :--- | :--- |
| **`SUPERADMIN`** | Dueño / Sistemas | Creación de usuarios, edición de nombres, cambio de roles, reseteo de claves con contraseña temporal y acceso exclusivo al **Registro de Auditoría**. | No interviene en caja ni accede a historias clínicas. |
| **`ADMIN`** | Recepción / Caja | Altas y edición de propietarios/mascotas, control de planes (Socio Mensual / Pago Único), cobro de medicamentos, corrección de montos y registro de devoluciones. | **No ve** diagnósticos, alertas médicas ni historias clínicas. |
| **`VET`** | Médico Veterinario | Historias clínicas (vista de 5 años + archivo histórico), registro de alimento/ración, edición de evoluciones, impresión legal (Ley N° 18.471), alertas médicas y suministro de hasta 5 medicamentos por consulta. | **No ve** precios, montos cobrados ni estados de cuenta. |

---

## 🛡️ Panel de SUPERADMIN y Auditoría Inmutable

### Gestión de Usuarios
* **Cuentas individuales:** El `SUPERADMIN` crea cuentas personales para cada recepcionista (`ADMIN`) y médico (`VET`), asegurando que cada acción quede firmada por la persona real.
* **Edición y recuperación:** Permite corregir nombres completos, reasignar roles y generar claves temporales aleatorias (`vet-xxxxxx`) que obligan al usuario a definir una nueva contraseña al iniciar sesión.

### Registro de Auditoría (`/admin/auditoria`)
* **Acceso exclusivo:** Bloqueado con error `403` para cualquier rol distinto a `SUPERADMIN`.
* **Trazabilidad completa:** Registra automáticamente cada inicio de sesión (`LOGIN`), alta y edición de pacientes, renovaciones de plan, evoluciones clínicas, suministros, ediciones, cobros, correcciones de montos, devoluciones y cambios de usuarios.
* **Datos registrados:** Fecha y hora exacta, usuario, rol, tipo de acción, detalle completo, **identificador de Equipo / PC** y dirección IP de origen.
* **Búsqueda y filtros:** Permite filtrar los movimientos por tipo de acción, usuario, detalle, equipo o IP.

---

## 💊 Flujo de Medicamentos, Edición y Devoluciones

El circuito entre consultorio y mostrador funciona directamente desde la ficha de cada paciente:

1. **Suministro (`VET`):** El veterinario carga hasta **5 ítems** por consulta indicando tipo (*Inyección*, *Pastillas*, *Otro*), medicamento/insumo y cantidad/dosis. Mientras un ítem siga `PENDIENTE` en caja, puede **editarlo o eliminarlo**.
2. **Cobro en caja (`ADMIN`):** En la ficha del paciente aparecen los medicamentos pendientes cargados por el médico. El administrativo ingresa el monto y registra el cobro.
3. **Corrección de precios (`ADMIN`):** Si hubo un error al ingresar el importe de un medicamento ya cobrado, el administrativo puede **corregir el monto** directamente en el historial; el cambio queda asentado con el monto anterior y el nuevo en la auditoría.
4. **Devoluciones (`ADMIN`):** Los cobros nunca se borran. Si corresponde reintegrar dinero al cliente, el botón **Devolver** cambia el estado del registro a `DEVUELTO` (con confirmación previa), bloquea futuras ediciones y deja constancia en caja y en la auditoría.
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

1. **Respaldo preventivo de la base de datos (local, excluido de Git):**
   ```bash
   docker compose exec db sh -c 'mariadb-dump -u root -p"$MARIADB_ROOT_PASSWORD" veterinaria' > respaldo_clinica.sql
   ```
2. **Actualización y reconstrucción:**
   ```bash
   git pull origin main
   docker compose up --build -d
   ```

> [!CAUTION]
> **ADVERTENCIA CRÍTICA:** Nunca ejecutes `docker compose down -v`. La bandera `-v` elimina el volumen de MariaDB y borrará permanentemente todos los registros de la clínica.

---

## 📄 Licencia

Este proyecto se distribuye bajo la licencia **GNU AGPLv3**.
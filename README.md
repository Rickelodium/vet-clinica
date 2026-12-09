# 🐾 Sistema de Gestión para Clínica Veterinaria (VetsLAN)

<p align="center">
  <b>Software libre, seguro y autohospedado para la gestión integral de clínicas veterinarias en red local.</b>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Versi%C3%B3n-1.5.0-1b4965?style=flat-square" alt="Versión 1.5.0">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-005571?style=flat-square&logo=fastapi" alt="FastAPI">
  <img src="https://img.shields.io/badge/MariaDB-11-003545?style=flat-square&logo=mariadb" alt="MariaDB">
  <img src="https://img.shields.io/badge/Docker-Containerized-2496ED?style=flat-square&logo=docker" alt="Docker">
  <img src="https://img.shields.io/badge/Nginx-Reverse%20Proxy-009639?style=flat-square&logo=nginx" alt="Nginx">
  <img src="https://img.shields.io/badge/Licencia-GNU%20AGPLv3-blue.svg?style=flat-square" alt="Licencia AGPLv3">
</p>

---

## 🎯 ¿Qué es VetsLAN?

VetsLAN es una aplicación web dockerizada diseñada para operar **100% en red local (LAN) sin depender de internet** mediante un proxy inverso con **Nginx** (puerto 8080). Permite que consultorios y recepción trabajen en simultáneo desde cualquier navegador sin pagar licencias comerciales, manteniendo una separación estricta entre la información médica, la caja y la administración del sistema.

---

## ✨ Novedades de la versión v1.5.0 (Nuevas Tarifas, Bonificaciones de Socios, Caja Automática y Control de Bajas)

### 💳 Planes, Tarifas y Bonificaciones
* **Consulta Particular (Sin afiliación):** **$1.600** por consulta aislada (atención inmediata, sin compromiso mensual ni descuentos en tienda, cirugías o urgencias).
* **Socio Mensual:** **$450/mes** — cubre **30 días** con **tolerancia hasta el día 15 del mes siguiente** y **10% de descuento** desde el día 1 en medicación, alimento y juguetes. Incluye **permanencia mínima de 6 meses** y **período de carencia de 30 días en consultas** para altas nuevas (eliminable abonando matrícula/consulta inmediata de **$1.600**). *No incluye bonificación en cirugías ni prioridad/bonificación en urgencias.*
* **Socio Anual Contado (20% OFF exclusivo contado):** **$4.320/año** en vez de $5.400 (ahorro de **$1.080**, equivale a $360/mes) — cobertura de **12 meses (365 días) + 15 días de tolerancia**, **sin carencia**, **10% OFF** en medicación, alimento y juguetes, **15% OFF exclusivo en cirugías (castración, etc.)** y **⚡ prioridad de atención + 50% OFF exclusivo en urgencias**.
* **Baja automática a los 60 días y reactivación:** Al superar **60 días sin pago de cuotas**, el socio pasa automáticamente a **Dado de Baja** (pierde el 10% OFF). Si abona la **deuda acumulada + el mes/plan en curso** (calculado automáticamente en pantalla), recupera de inmediato todos sus derechos.

### 🧮 Caja sin Cuentas Manuales y Venta en Mostrador
* **Descuento automático por rubro y cálculo en vivo:** Separación clara entre **Consultorio → Caja** (medicación, cirugías y urgencias enviadas por el veterinario) y **Venta en Mostrador** (solo **Alimento / Ración, Juguetes y Accesorios** que no realiza el veterinario). Al ingresar el precio de lista se calcula al instante el descuento correspondiente (`10%`, `15%`, `50%` o `0%`), mostrando los beneficios Premium (`15% OFF` cirugías y `⚡ prioridad + 50% OFF` urgencias) únicamente en socios anuales Premium.
* **Historial de pagos de cuotas/planes y alertas mejoradas:** Registro completo de altas, renovaciones y reactivaciones por propietario en la ficha, guía rápida de tarifas, recordatorio para ofrecer el plan anual y filtros por estado (`Al día`, `En tolerancia hasta el 15`, `En carencia`, `En mora` y `Dados de baja`).
* **Restauración / Upload de Base de Datos (`SUPERADMIN`):** Botón en **Respaldos BD** (`/admin/respaldos`) para subir un archivo `.sql` descargado (hasta 50 MB) o restaurar directamente cualquier respaldo guardado en el servidor, exigiendo contraseña de `SUPERADMIN` + confirmación, creando antes una **copia preventiva automática** (`respaldo_pre_restauracion_*.sql`), validando la seguridad del SQL y aplicando migraciones de esquema si el respaldo fuera de una versión anterior.

---

## ✨ Novedades de la versión v1.4.1 (Conexión a la base de datos y despliegue)

* **Arranque sin errores de conexión:** la contraseña de la base de datos se transmite en **UTF-8**. Antes se codificaba en latin-1 y cualquier contraseña con acento (por ejemplo `ñ`) provocaba un `Access denied (1045)` que impedía levantar la aplicación.
* **Reintentos de conexión:** la aplicación espera a que MariaDB esté disponible antes de fallar. `depends_on: condition: service_healthy` no es respetado por `podman-compose` (lo traduce a `--requires`, que solo ordena el arranque).
* **Error accionable:** un `1045` ya no muestra el traceback crudo de PyMySQL, sino un mensaje que explica el desfase de credenciales y apunta a `scripts/resync-credenciales.sh`.
* **Esquema autosuficiente:** el esquema SQL (`db/schema.sql`) viaja dentro de la imagen y se aplica en cada arranque, así la aplicación ya no depende de que el script de inicialización del volumen se haya ejecutado. Los datos de prueba van aparte en `db/seed.sql` y son idempotentes.
* **Despliegue que funciona:** los mounts llevan el relabel `:Z` de SELinux (sin él, Nginx no puede leer su configuración y se cae) y el sistema entra por el puerto **8080**, que es el único publicable en Podman rootless.
* **Respaldos que sí se guardan:** `APP_UID`/`APP_GID` permiten que la aplicación (sin privilegios) escriba en `./backups`, y los errores ya no se ocultan.
* **Rutas absolutas:** la aplicación ya no depende del directorio de trabajo desde el que se lanza.

---

## ✨ Novedades de la versión v1.4.0 (Endurecimiento de Seguridad, Estabilidad y Rendimiento)

### 🔐 Seguridad y Control de Acceso
* **Protección CSRF global:** Todos los formularios `POST` (incluyendo la descarga de respaldos manuales) exigen validación de token CSRF por sesión.
* **Sesiones revalidadas contra base de datos:** Cambios de rol, desactivaciones de cuenta o reseteos de clave se aplican en tiempo real. Además, el cambio obligatorio de contraseña (`debe_cambiar_password`) se exige en **todas** las rutas del sistema.
* **Aislamiento estricto de perfiles:** Bloqueo explícito de `SUPERADMIN` sobre fichas clínicas (`/paciente/{id}`), verificación de clave actual en cambios voluntarios de contraseña y botón para **activar/desactivar cuentas** desde el panel de usuarios.
* **Protección contra fuerza bruta y auditoría ampliada:** Rate limiting en `/login`, registro de intentos fallidos (`LOGIN_FALLIDO`), cierres de sesión (`LOGOUT`) y descargas de respaldos almacenados (`DESCARGAR_RESPALDO_ARCHIVO`).
* **Mensajes flash en sesión:** Las claves temporales generadas al resetear usuarios ya no viajan en la URL ni quedan grabadas en logs de Nginx o historial del navegador.
* **Cabeceras y entorno endurecidos:** Validación obligatoria de `SECRET_KEY`, desactivación por defecto de `/docs` y `/openapi.json`, cabecera `Content-Security-Policy` (CSP), lectura segura de IP real (`X-Real-IP`) y validación estricta de `username` y cookie de puesto (`vet_equipo`).

### ⚡ Rendimiento y Operación 100% Offline
* **Gráfica de saldos 100% local (sin CDN):** Se eliminó la dependencia externa de `Chart.js`; la gráfica financiera ahora se renderiza localmente con `app/static/chart_saldos.js` para operar sin conexión a internet.
* **Pool de conexiones a MariaDB:** Reutilización thread-safe de conexiones en lugar de abrir y cerrar TCP en cada petición.
* **Dashboard optimizado en SQL:** Los totales de saldos y avisos a dueños se calculan mediante agregación en base de datos usando índices (`idx_fecha_ultimo_pago`), evitando cargar toda la tabla en memoria y evitando doble conteo cuando un propietario tiene varias mascotas.
* **Respaldos consistentes y en streaming:** Los volcados `.sql` ahora corren con `START TRANSACTION WITH CONSISTENT SNAPSHOT`, escritura por lotes en streaming (bajo uso de RAM) y ejecución fuera del event loop (`asyncio.to_thread`) con renombrado atómico.
* **Zona horaria local (`TZ`) y scheduler mejorado:** Contenedores configurados con `tzdata` y `TZ=America/Montevideo` por defecto, chequeo cada 20 segundos y soporte seguro para meses cortos en respaldos mensuales.
* **Nginx y modo oscuro pulidos:** Compresión `gzip`, caché de archivos estáticos, animaciones GPU (`transform: translate3d`) y modo oscuro unificado en todas las pantallas (incluyendo login y KPIs).

---

## ✨ Historial de versiones anteriores

* **v1.3.5:** Panel de Respaldos BD (`SUPERADMIN`), descarga manual `.sql`, programación por almanaque (fecha única, diario, semanal, mensual) y trazabilidad en auditoría.
* **v1.3.4:** Modo oscuro global, impresión automática en fondo blanco/negro, portada animada en `SUPERADMIN` y estilos centralizados en `app/static/style.css`.
* **v1.3.0 / v1.3.2:** Campo `Alimento / Ración`, suministro múltiple de hasta 5 medicamentos por consulta, edición de nombres y usernames en `SUPERADMIN`, e identificador de Equipo/PC en auditoría.

---

## 🔐 Seguridad, Roles y Control de Acceso

El sistema utiliza contraseñas cifradas con **bcrypt**, sesiones firmadas con expiración por turno (12 h), protección CSRF, cabeceras HTTP de protección (CSP, `X-Frame-Options`, `X-Content-Type-Options`) y cambio obligatorio de contraseña en el primer ingreso o tras un reseteo. El acceso está dividido en **3 perfiles cerrados**:

| Rol | Perfil | Permisos Clave | Restricciones |
| :--- | :--- | :--- | :--- |
| **`SUPERADMIN`** | Dueño / Sistemas | Creación de usuarios, edición de nombres/usuarios, cambio de roles, activación/desactivación de cuentas, reseteo de claves, respaldos de BD y acceso exclusivo al **Registro de Auditoría**. | No interviene en caja ni accede a fichas o historias clínicas. |
| **`ADMIN`** | Recepción / Caja | Altas y edición de propietarios/mascotas (reutilizando propietarios por C.I.), control de planes (Socio Mensual / Pago Único), cobro de medicamentos, corrección de montos y registro de devoluciones. | **No ve** diagnósticos, alertas médicas ni historias clínicas. |
| **`VET`** | Médico Veterinario | Historias clínicas (vista de 5 años + archivo histórico), registro de alimento/ración, edición de evoluciones, impresión legal (Ley N° 18.471), alertas médicas y suministro de hasta 5 medicamentos por consulta. | **No ve** precios, montos cobrados ni estados de cuenta. |

---

## 🛡️ Panel de SUPERADMIN y Auditoría

### Gestión de Usuarios
* **Cuentas individuales:** El `SUPERADMIN` crea cuentas personales para cada recepcionista (`ADMIN`) y médico (`VET`), obligando a definir una clave propia en el primer ingreso.
* **Control en tiempo real:** Permite corregir nombres completos y usernames, reasignar roles, **desactivar/reactivar cuentas** (cerrando sesiones activas al instante) y generar claves temporales aleatorias mostradas por única vez mediante sesión segura.

### Registro de Auditoría (`/admin/auditoria`)
* **Acceso exclusivo:** Bloqueado con error `403` para cualquier rol distinto a `SUPERADMIN`.
* **Trazabilidad completa:** Registra inicios de sesión exitosos (`LOGIN`), intentos fallidos (`LOGIN_FALLIDO`), cierres de sesión (`LOGOUT`), altas/ediciones de pacientes, renovaciones, evoluciones clínicas, suministros, cobros, correcciones, devoluciones, cambios de usuarios y descargas de respaldos.
* **Datos registrados:** Fecha y hora local exacta, usuario, rol, tipo de acción, detalle completo, **identificador de Equipo / PC** y dirección IP real (`X-Real-IP`).

---

## 💊 Flujo de Medicamentos, Edición y Devoluciones

1. **Suministro (`VET`):** El veterinario carga hasta **5 ítems** por consulta indicando tipo (*Inyección*, *Pastillas*, *Otro*), medicamento/insumo y cantidad/dosis. Mientras un ítem siga `PENDIENTE` en caja, puede **editarlo o eliminarlo**.
2. **Cobro en caja (`ADMIN`):** En la ficha del paciente aparecen los medicamentos pendientes cargados por el médico. El administrativo ingresa el monto y registra el cobro.
3. **Corrección de precios (`ADMIN`):** Si hubo un error al ingresar el importe de un medicamento ya cobrado, el administrativo puede **corregir el monto** dejando asentado el monto anterior y el nuevo en la auditoría.
4. **Devoluciones (`ADMIN`):** Los cobros nunca se borran. El botón **Devolver** cambia el estado a `DEVUELTO` (con confirmación previa), bloquea futuras ediciones y deja constancia en auditoría.

---

## 🚀 Requisitos Previos

* Computadora o servidor local con **Docker** y **Docker Compose** instalados.

---

## 🛠️ Instalación en 3 Pasos

1. **Clona el repositorio:**
   ```bash
   git clone https://github.com/Rickelodium/vet-clinica.git
   cd vet-clinica
   ```

2. **Crea el archivo de configuración `.env`:**
   Copia el archivo de ejemplo y completa tus credenciales (se recomienda una `SECRET_KEY` de al menos 32 caracteres aleatorios):
   ```bash
   cp .env.example .env
   ```
   Variables principales en `.env`:
   ```env
   DB_HOST=db
   DB_NAME=veterinaria
   DB_USER=vet_user
   DB_PASSWORD=tu_contraseña_segura
   DB_ROOT_PASSWORD=otra_contraseña_segura_para_root
   SECRET_KEY=una-clave-larga-y-aleatoria-de-mas-de-32-caracteres
   TZ=America/Montevideo
   HTTPS_ONLY=false

   # Usuario del sistema (id -u / id -g): la app corre sin privilegios y
   # escribe en ./backups, que le pertenece a este usuario.
   APP_UID=1000
   APP_GID=1000
   ```
   > La contraseña admite acentos y caracteres especiales: la aplicación la
   > transmite en UTF-8. Lo que **no** puede hacer es cambiarse en un volumen
   > ya creado (ver *Solución de problemas*).

3. **Levanta el sistema con Docker:**
   ```bash
   docker compose up --build -d
   ```
   Con Podman se usa `podman-compose up --build -d`. En Podman el archivo
   `docker-compose.yml` incluye `userns_mode: keep-id`, necesario para que el
   usuario sin privilegios de la aplicación pueda escribir en `./backups`; con
   Docker real esa línea se puede borrar.

> [!NOTE]
> Si el contenedor `vet_web` necesita escribir respaldos automáticos en la carpeta local `backups/`, `APP_UID`/`APP_GID` deben coincidir con tu usuario (`id -u` / `id -g`).

---

## 💡 Primer Ingreso

1. Abre el navegador en **`http://localhost:8080/login`** (o desde otra PC de la clínica usando `http://<IP-del-servidor>:8080/login`).
2. **En instalaciones nuevas** (base de datos vacía), inicia sesión con la cuenta inicial de `SUPERADMIN`:
   * **Usuario:** `admin`
   * **Contraseña:** `admin`
   * El sistema te obligará a cambiar la contraseña inmediatamente antes de habilitar los paneles.
3. **En actualizaciones sobre una clínica existente** (volumen `vet_db_data` ya creado), conserva exactamente tus usuarios y contraseñas actuales. Solo deberás volver a iniciar sesión en `/login` con tus credenciales habituales.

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

## 🩺 Solución de problemas

### `Access denied for user 'vet_user'@'...' (using password: YES)`

Las variables `MARIADB_USER` y `MARIADB_PASSWORD` **sólo se aplican cuando el volumen se crea por primera vez**. Si el volumen ya existía y cambiaste la contraseña en el `.env`, MariaDB sigue guardando la anterior y la aplicación no puede entrar.

Solución (re-sincroniza la contraseña con el valor actual del `.env`):
```bash
scripts/resync-credenciales.sh
```

### `rootlessport cannot expose privileged port 80`

En Podman rootless no se pueden publicar puertos menores a 1024. Por eso el sistema entra por el **puerto 8080**. Para usar el 80 hay que habilitarlo en el sistema:
```bash
echo "net.ipv4.ip_unprivileged_port_start=80" | sudo tee /etc/sysctl.d/99-unprivileged-ports.conf
sudo sysctl --system
```

### `nginx: [emerg] open() "/etc/nginx/conf.d/default.conf" failed (13: Permission denied)`

Falta el relabel de SELinux en el mount de la configuración. El `docker-compose.yml` lo resuelve con `ro,Z`; si editás el compose, no lo quites.

### Los respaldos automáticos no aparecen en `backups/`

Revisá el log de la aplicación: `docker compose logs web | grep -i respaldo`. Si el directorio no es escribible, el aviso lo indica. Verificá que `APP_UID`/`APP_GID` del `.env` coincidan con tu usuario (`id -u` / `id -g`).

### La aplicación reinicia en bucle

```bash
docker compose logs web --tail 50
```
Casi siempre es una diferencia entre la contraseña del `.env` y la guardada en el volumen (ver el primer caso de esta sección).

---

## 📄 Licencia

Este proyecto se distribuye bajo la licencia **GNU AGPLv3**.

## 🤝 Contribuidores y Agradecimientos

* **[@nikolasribeiro](https://github.com/nikolasribeiro)** — Corrección de arranque con contraseñas UTF-8, despliegue simplificado (compatible con Podman rootless), mejoras de seguridad en auditoría/cobros y optimización de respaldos ([#1](https://github.com/Rickelodium/vet-clinica/pull/1)).

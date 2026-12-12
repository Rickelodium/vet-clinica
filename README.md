# 🐾 Sistema de Gestión para Clínica Veterinaria (VetsLAN)

<p align="center">
  <b>Software libre, seguro y autohospedado para la gestión integral de clínicas veterinarias en red local y listo para escalar.</b>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Versi%C3%B3n-1.5.2-1b4965?style=flat-square" alt="Versión 1.5.2">
  <img src="https://img.shields.io/badge/Cifrado-AES--256--GCM%20%2B%20scrypt-b45309?style=flat-square" alt="Cifrado AES-256-GCM + scrypt">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-005571?style=flat-square&logo=fastapi" alt="FastAPI">
  <img src="https://img.shields.io/badge/MariaDB-11-003545?style=flat-square&logo=mariadb" alt="MariaDB">
  <img src="https://img.shields.io/badge/Alembic-Migrations-0f766e?style=flat-square" alt="Alembic">
  <img src="https://img.shields.io/badge/Docker-Containerized-2496ED?style=flat-square&logo=docker" alt="Docker">
  <img src="https://img.shields.io/badge/Nginx-Reverse%20Proxy-009639?style=flat-square&logo=nginx" alt="Nginx">
  <img src="https://img.shields.io/badge/Licencia-GNU%20AGPLv3-blue.svg?style=flat-square" alt="Licencia AGPLv3">
</p>

---

## 🎯 ¿Qué es VetsLAN?

VetsLAN es una aplicación web dockerizada diseñada para operar **100% en red local (LAN) sin depender de internet** mediante un proxy inverso con **Nginx** (puerto 8081) y preparada para crecer hacia HTTPS, múltiples workers, pasarelas POS y sucursales. Permite que consultorios y recepción trabajen en simultáneo desde cualquier navegador sin pagar licencias comerciales, manteniendo una separación estricta entre la información médica, la caja y la administración del sistema.

---

## ✨ Novedades de la versión v1.5.2 (Bóveda de Cifrado Alto y Respaldos Cifrados `.vetenc`)

> Ver también las notas de lanzamiento completas y guía de actualización en [RELEASE_NOTES.md](RELEASE_NOTES.md).

### 🔐 Bóveda de Cifrado Alto y Cierre de Base de Datos (`SUPERADMIN` → `/admin/boveda`)
* **Botón directo "🔐 Cifrado Alto" en `SUPERADMIN`:** Visible desde el panel principal (`/admin/usuarios`) y desde Respaldos BD (`/admin/respaldos`), mostrando en tiempo real si la bóveda está **Desactivada**, **Abierta (Cifrada)** o **🔒 CERRADA (Sellada)**.
* **Cifrado de sobre (*Envelope Encryption*) `AES-256-GCM + scrypt`:**
  * Genera una llave aleatoria de datos (**DEK de 256 bits**) que cifra en MariaDB los campos sensibles de **`propietarios`**, **`pacientes`**, **`historias_clinicas`**, **`suministros_medicamentos`**, **`pagos_planes`** y **`auditoria_logs`** usando **AES-256-GCM** con nonce aleatorio de 96 bits por valor.
  * Mantiene búsquedas y unicidad de C.I. mediante **Blind Index HMAC-SHA256** (`BIv1:...`) en `propietarios.cedula_normalizada`, sin exponer jamás la cédula en texto plano dentro de MariaDB.
  * La DEK se envuelve por separado con dos claves derivadas por **`scrypt` (64 MiB por derivación)**: la **contraseña maestra elegida libremente por el `SUPERADMIN`** y un **Código de Recuperación imprimible de 160 bits** (`VETS-XXXX-...`).
  * **Conocimiento cero en disco:** ni la contraseña maestra, ni el código de recuperación ni la DEK descifrada se almacenan jamás en disco, base de datos ni `.env`. Mientras la clínica trabaja, la DEK vive **exclusivamente en memoria RAM**.
* **Cierre / Sellado instantáneo y arranque protegido:**
  * Con el botón **"🔒 Cerrar / Sellar Base Ahora"**, el `SUPERADMIN` borra inmediatamente la DEK de la RAM; toda operación de `ADMIN` y `VET` queda bloqueada con pantalla `503 Base de Datos Cerrada` hasta volver a desbloquearla.
  * Ante cualquier apagado, corte de luz o reinicio del servidor/contenedor, la base **siempre arranca cerrada (sellada)** por seguridad.
  * El desbloqueo cuenta con *rate limiting* persistente en BD (`__boveda__`) contra ataques de fuerza bruta y registro en auditoría (`BOVEDA_ACTIVAR`, `BOVEDA_SELLAR`, `BOVEDA_DESBLOQUEAR`, `BOVEDA_DESBLOQUEAR_FALLO`, `BOVEDA_CAMBIAR_CLAVE`, `BOVEDA_DESACTIVAR`).
* **Rotación instantánea y desactivación controlada:** El `SUPERADMIN` puede cambiar la contraseña maestra cuando quiera (con rotación opcional del código de recuperación) sin re-cifrar fila por fila, o descifrar completamente la base a texto plano desde la zona avanzada.
* **Migración Alembic `0003_v1_5_2_boveda_cifrado`:** Crea la tabla `config_boveda` y amplía automáticamente las columnas sensibles para almacenar ciphertexts `ENCv1:...` y blind indexes `BIv1:...`.

### 📦 Respaldos Portátiles Cifrados (`.vetenc`)
* Desde **Respaldos BD** (`/admin/respaldos`) o **Cifrado Alto** (`/admin/boveda`), el `SUPERADMIN` puede **descargar** o **guardar en `backups/`** copias completas comprimidas (`zlib`) y cifradas con **AES-256-GCM + scrypt** usando cualquier contraseña elegida al momento (con cabecera autenticada AAD contra manipulación).
* **Restauración nativa de `.vetenc` y `.sql`:** Permite subir o restaurar respaldos `.vetenc` del servidor ingresando la contraseña del archivo + la clave de `SUPERADMIN`. Al finalizar cualquier restauración, la RAM de la bóveda se sella automáticamente para evitar mezclar llaves.
* **Suite ampliada (`38/38` tests `pytest`):** 12 nuevas pruebas en `tests/test_boveda.py` cubriendo AES-256-GCM, blind index, código de recuperación, `.vetenc`, bloqueo `503` en modo sellado, cifrado transparente en escritura/búsqueda, ciclo de vida completo y auditoría **CSP estricta** sobre todas las plantillas HTML.

---

## ✨ Novedades de la versión v1.5.1 (Arquitectura Modular, Tarifas en BD, Precisión Financiera y Seguridad Endurecida)

### 🏗️ Refactorización y Preparación para Escalar
* **Arquitectura modular por capas:** Se dividió el monolito `app/main.py` en módulos especializados (`app/config.py`, `app/db.py`, `app/security.py`, `app/scheduler.py`, `app/services/planes.py`, `app/services/tarifas.py`, `app/services/respaldos.py` y routers separados en `app/routers/` para `auth`, `pacientes`, `caja`, `clinica` y `admin`).
* **Tarifas y políticas editables en Base de Datos (`/admin/tarifas`):** Nueva tabla `config_tarifas` gestionable en vivo desde el panel de `SUPERADMIN` (precios de consulta, cuota mensual, matrícula, porcentajes de descuento de tienda/cirugías/urgencias/anual, días de cobertura, tolerancia, carencia y baja automática), eliminando precios fijos en código, plantillas y JavaScript, con trazabilidad en auditoría (`ACTUALIZAR_TARIFAS`).
* **Migraciones versionadas con Alembic:** Incorporación de `alembic.ini` y `alembic/versions/` (`0001_esquema_base_v1_5_0` y `0002_v1_5_1_mejoras_escalabilidad`) compatibles con contraseñas UTF-8 y ejecutadas automáticamente al arranque.
* **Compatibilidad multi-worker real:**
  * Rate limiting de `/login` persistido en MariaDB (`login_intentos`), compartido entre todos los workers de Uvicorn.
  * Bloqueos distribuidos en MariaDB (`GET_LOCK`/`RELEASE_LOCK`) para migraciones, restauraciones y respaldos programados.
  * Nuevo proceso independiente `python -m app.scheduler` y servicio opcional `scheduler` (`--profile multiworker`) en `docker-compose.yml`, controlable mediante `ENABLE_BACKUP_SCHEDULER=false`.
* **Suite de pruebas automatizadas (`pytest`):** 26 pruebas unitarias y de integración en `tests/` cubriendo reglas de planes, redondeo `Decimal`, normalización de C.I., aislamiento de roles, CSRF, CSP estricta, parser/recuperación de respaldos y regresiones críticas.

### 🐛 Correcciones Clave de Negocio, Caja y Estabilidad
* **Protección del plan al sumar una segunda mascota:** Al registrar una nueva mascota para una C.I. ya existente en `/paciente/nuevo`, el sistema **conserva el plan vigente del propietario y no registra un cobro de alta duplicado** salvo que se marque explícitamente la casilla de sobrescribir plan. Además, en la ficha del paciente (`ADMIN`) se agregó el formulario directo **"+ Agregar otra mascota a este propietario"** (`/propietario/{id}/nueva-mascota`) y enlaces rápidos a las demás mascotas del mismo dueño.
* **Normalización y unicidad de Cédula (C.I.):** Nueva columna `propietarios.cedula_normalizada` con índice `UNIQUE` (`uq_propietario_cedula_norm`), normalización automática (`4.123.456-7` equivale a `41234567`), búsqueda tolerante con o sin puntos/guiones y validación anti-duplicados al editar propietarios.
* **Precisión monetaria con `Decimal` (`ROUND_HALF_UP`):** Todos los cálculos de planes, descuentos y cobros en caja migraron de `float` a `decimal.Decimal` exacto, listo para conciliación contable y futuras pasarelas POS.
* **Integridad contable en correcciones y devoluciones:** Corregir un cobro o registrar una devolución ahora preserva la `fecha_cobro` original y guarda la marca de modificación en la nueva columna `suministros_medicamentos.actualizado_en`.
* **Parámetros completos en caja:** `cobrar_medicamento` y `venta_mostrador` envían `fecha_alta_socio`, `sin_carencia` y las tarifas vigentes de BD al cálculo de estado de plan.
* **Dashboard paginado sin recorte a 500 registros:** Se eliminó el `LIMIT 500` previo al filtro por estado en `/`, se añadió paginación real (`?page=N`) y caché liviana TTL del resumen financiero (invalidada automáticamente en cada alta, edición o pago).
* **Recuperación automática ante fallo parcial en restauraciones SQL:** Ante un error a mitad de una restauración (donde `DROP/CREATE TABLE` provoca commit implícito en MariaDB), el sistema revierte automáticamente re-aplicando la copia preventiva recién creada.

### 🔐 CSP Estricta, Plantilla HTTPS y Limpieza
* **Content-Security-Policy estricta sin `'unsafe-inline'`:** Se eliminaron todos los bloques `<style>`, atributos `style="..."`, scripts embebidos y manejadores `onclick`/`onsubmit`/`onchange` de las plantillas HTML, consolidándolos en `app/static/style.css` y `app/static/app.js`.
* **Plantilla Nginx HTTPS/TLS lista para producción:** Nuevo archivo `nginx/nginx-https.conf.example` con TLS 1.2/1.3, redirección HTTP→HTTPS, HSTS y `X-Forwarded-Proto https` (y cabecera `Strict-Transport-Security` automática cuando `HTTPS_ONLY=true`).
* **Limpieza del repositorio:** Eliminación del directorio residual vacío `db/init.sql/`, eliminación del bloque muerto `clave_temporal` en `admin_usuarios.html` y actualización completa de `.env.example` (`APP_UID`, `APP_GID`, `DB_POOL_SIZE`, `ENABLE_BACKUP_SCHEDULER`, `ENABLE_DOCS`).

---

## ✨ Novedades de la versión v1.5.0 (Nuevas Tarifas, Bonificaciones de Socios, Caja Automática y Control de Bajas)

### 💳 Planes, Tarifas y Bonificaciones
* **Consulta Particular (Sin afiliación):** **$1.600** por consulta aislada (atención inmediata, sin compromiso mensual ni descuentos en tienda, cirugías o urgencias).
* **Socio Mensual:** **$450/mes** — cubre **30 días** con **tolerancia hasta el día 15 del mes siguiente** y **10% de descuento** desde el día 1 en medicación, alimento y juguetes. Incluye **permanencia mínima de 6 meses** y **período de carencia de 30 días en consultas** para altas nuevas (eliminable abonando matrícula/consulta inmediata de **$1.600**). *No incluye bonificación en cirugías ni prioridad/bonificación en urgencias.*
* **Socio Anual Contado (20% OFF exclusivo contado):** **$4.320/año** en vez de $5.400 (ahorro de **$1.080**, equivale a $360/mes) — cobertura de **12 meses (365 días) + 15 días de tolerancia**, **sin carencia**, **10% OFF** en medicación, alimento y juguetes, **15% OFF exclusivo en cirugías (castración, etc.)** y **⚡ prioridad de atención + 50% OFF exclusivo en urgencias**.
* **Baja automática a los 60 días y reactivación:** Al superar **60 días sin pago de cuotas**, el socio pasa automáticamente a **Dado de Baja** (pierde el 10% OFF). Si abona la **deuda acumulada + el mes/plan en curso** (calculado automáticamente en pantalla), recupera de inmediato todos sus derechos.

### 🧮 Caja sin Cuentas Manuales, Venta en Mostrador y Restauración de BD
* **Descuento automático por rubro y cálculo en vivo:** Separación clara entre **Consultorio → Caja** (medicación, cirugías y urgencias enviadas por el veterinario) y **Venta en Mostrador** (solo **Alimento / Ración, Juguetes y Accesorios** que no realiza el veterinario). Con `app/static/caja_descuentos.js`, al ingresar el precio de lista se calcula al instante el descuento correspondiente (`10%`, `15%`, `50%` o `0%`), mostrando los beneficios Premium únicamente en socios anuales Premium.
* **Historial de pagos de cuotas/planes y alertas mejoradas:** Tabla `pagos_planes` con registro completo de altas, renovaciones y reactivaciones por propietario en la ficha, guía rápida de tarifas y filtros por estado (`Al día`, `En tolerancia`, `En carencia`, `En mora` y `Dados de baja`).
* **Restauración / Upload de Base de Datos (`SUPERADMIN`):** En **Respaldos BD** (`/admin/respaldos`) se puede subir un `.sql` (hasta 50 MB) o restaurar cualquier respaldo guardado en el servidor, exigiendo contraseña de `SUPERADMIN` + confirmación, creando copia preventiva automática (`respaldo_pre_restauracion_*.sql`), validando la seguridad del SQL y aplicando migraciones pendientes.

---

## ✨ Historial de versiones anteriores

* **v1.4.1:** Contraseñas de BD en UTF-8 (evita error `1045` con tildes/`ñ`), reintentos de conexión a MariaDB, esquema autosuficiente, relabel `:Z` para SELinux/Podman rootless y `scripts/resync-credenciales.sh`.
* **v1.4.0:** Protección CSRF global, sesiones revalidadas en tiempo real contra BD, rate limiting en `/login`, gráfica de saldos 100% local (`chart_saldos.js`), pool de conexiones a MariaDB y respaldos en streaming consistente.
* **v1.3.5:** Panel de Respaldos BD (`SUPERADMIN`), descarga manual `.sql`, programación por almanaque y trazabilidad en auditoría.
* **v1.3.4:** Modo oscuro global, impresión automática en fondo blanco/negro y portada animada en `SUPERADMIN`.
* **v1.3.0 / v1.3.2:** Campo `Alimento / Ración`, suministro múltiple de hasta 5 medicamentos por consulta, edición de nombres/usernames e identificador de Equipo/PC en auditoría.
* **v1.2.0:** Módulo de suministros de medicamentos, cobros en caja, corrección de montos, devoluciones no destructivas (`DEVUELTO`) y despliegue LAN con Nginx.
* **v1.1.0:** Reseteo de contraseñas desde `SUPERADMIN` y ayudas paso a paso.
* **v1.0.0:** Versión inicial con buscador de pacientes, historias clínicas (5 años + archivo histórico e impresión legal Ley N° 18.471), gestión de roles (`SUPERADMIN`, `ADMIN`, `VET`) y licencia GNU AGPLv3.

---

## 💳 Resumen de Planes y Tarifas por Defecto *(Editables en `/admin/tarifas`)*

| Plan | Tarifa inicial | Cobertura y Tolerancia | Carencia en Consultas | Tienda y Medicación | Cirugías y Urgencias |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Consulta Particular** | **$1.600** por consulta | Pago aislado sin compromiso mensual | Sin carencia (inmediata) | Sin descuento (`0%`) | Sin descuento (`0%`) |
| **Socio Mensual** | **$450 / mes** *(permanencia mín. 6 meses)* | 30 días + tolerancia hasta el **día 15** del mes siguiente | 30 días en altas nuevas *(eliminable con matrícula de $1.600)* | **10% OFF** desde el día 1 | Sin bonificación especial |
| **Socio Anual Premium (Contado)** | **$4.320 / año** *(20% OFF, ahorra $1.080)* | 365 días + **15 días** de tolerancia | **Sin carencia** | **10% OFF** desde el día 1 | **15% OFF** cirugías + **⚡ prioridad y 50% OFF** urgencias |

> [!NOTE]
> Todos estos valores (precios, porcentajes y plazos en días) se pueden ajustar en caliente desde **`SUPERADMIN` → Tarifas y Planes** (`/admin/tarifas`).

---

## 🔐 Seguridad, Roles y Control de Acceso

El sistema utiliza contraseñas cifradas con **bcrypt**, sesiones firmadas con expiración por turno (12 h), protección CSRF, **CSP estricta sin `'unsafe-inline'`** (`script-src 'self'; style-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `HSTS` opcional bajo HTTPS, rate limiting persistente en BD y cambio obligatorio de contraseña en el primer ingreso o tras un reseteo. El acceso está dividido en **3 perfiles cerrados**:

| Rol | Perfil | Permisos Clave | Restricciones |
| :--- | :--- | :--- | :--- |
| **`SUPERADMIN`** | Dueño / Sistemas | Gestión de usuarios y roles, activación/desactivación de cuentas, reseteo de claves, **Bóveda de Cifrado Alto y Cierre de BD (`/admin/boveda`)**, **configuración de Tarifas y Planes (`/admin/tarifas`)**, respaldos manuales/programados/cifrados (`.sql` y `.vetenc`), **restauración de BD** y acceso exclusivo al **Registro de Auditoría**. | No interviene en caja ni accede a fichas o historias clínicas. |
| **`ADMIN`** | Recepción / Caja | Altas y edición de propietarios/mascotas (con C.I. normalizada única y alta de mascotas adicionales sin alterar plan), gestión de planes, renovaciones, reactivaciones de bajas, historial de pagos, cobro de consultorio con descuentos automáticos en `Decimal`, **ventas en mostrador**, corrección de montos (preservando `fecha_cobro`) y devoluciones. | **No ve** diagnósticos, alertas médicas ni historias clínicas. |
| **`VET`** | Médico Veterinario | Historias clínicas (vista de 5 años + archivo histórico), registro de alimento/ración, edición de evoluciones, impresión legal (Ley N° 18.471), alertas médicas y suministro de hasta 5 ítems por consulta (*Inyección*, *Pastillas*, *Cirugía*, *Urgencia*, *Otro*). | **No ve** precios, montos cobrados ni estados de cuenta. |

---

## 🚀 Requisitos Previos

* Computadora o servidor local con **Docker** y **Docker Compose** (o **Podman** y **Podman Compose** en modo rootless) instalados.

---

## 🛠️ Instalación en 3 Pasos

1. **Clona el repositorio:**
   ```bash
   git clone https://github.com/Rickelodium/vet-clinica.git
   cd vet-clinica
   ```

2. **Crea el archivo de configuración `.env`:**
   ```bash
   cp .env.example .env
   ```
   Variables principales en `.env`:
   ```env
   DB_HOST=db
   DB_PORT=3306
   DB_NAME=veterinaria
   DB_USER=vet_user
   DB_PASSWORD=tu_contraseña_segura
   DB_ROOT_PASSWORD=otra_contraseña_segura_para_root
   DB_POOL_SIZE=16
   SECRET_KEY=una-clave-larga-y-aleatoria-de-mas-de-32-caracteres
   TZ=America/Montevideo
   HTTPS_ONLY=false
   ENABLE_BACKUP_SCHEDULER=true
   ENABLE_DOCS=false
   APP_UID=1000
   APP_GID=1000
   ```

3. **Levanta el sistema:**
   ```bash
   docker compose up --build -d
   ```
   *(En Podman se usa `podman-compose up --build -d`. En Docker real puedes quitar la línea `userns_mode: keep-id` de `docker-compose.yml` si lo prefieres.)*

---

## 🛡️ Guía de Uso Responsable: Bóveda de Cifrado Alto y Respaldos `.vetenc`

### 1. Cómo activar el Cifrado Alto por primera vez
1. Inicia sesión como **`SUPERADMIN`** y pulsa el botón **🔐 Cifrado Alto** (`/admin/boveda`).
2. Ingresa tu contraseña actual de `SUPERADMIN` y elige tu **Contraseña Maestra de Cifrado Alto** (mínimo 8 caracteres; recomendado 12+ caracteres).
3. Deja marcada la opción **"Guardar copia preventiva cifrada (`.vetenc`)"** para contar con un respaldo inmediato protegido en `backups/`.
4. Pulsa **🔐 Activar Cifrado Alto Ahora**.
5. **Paso crítico — Código de Recuperación:** en pantalla aparecerá **una única vez** el código `VETS-XXXX-...` de 160 bits. Usa el botón **🖨️ Imprimir Hoja de Recuperación** y guárdalo en un lugar físico seguro (caja fuerte o sobre sellado fuera del servidor).

### 2. Operación diaria: Cerrar (Sellar) y Abrir (Desbloquear) la base
* **Al finalizar la jornada (o cuando quieras bloquear la clínica):** entra a **🔐 Cifrado Alto** y pulsa **🔒 Cerrar / Sellar Base Ahora**. La clave desaparece de la RAM y nadie (`ADMIN` ni `VET`) podrá ver ni modificar registros.
* **Al iniciar la jornada (o tras reiniciar el servidor):** entra como `SUPERADMIN` → **🔐 Cifrado Alto**, ingresa tu Contraseña Maestra y pulsa **🔓 Abrir / Desbloquear Base de Datos**.
* **Si olvidaste la Contraseña Maestra:** selecciona **"Código de Recuperación de Emergencia"** para desbloquear la base y luego establece una nueva contraseña maestra desde **"2. Cambiar Contraseña de Cifrado Alto"**.

### 3. Respaldos cifrados `.vetenc`
* En **Respaldos BD** (`/admin/respaldos`) o **Cifrado Alto** (`/admin/boveda`), puedes generar en cualquier momento una copia `.vetenc` cifrada con la contraseña que elijas para guardar en un pendrive, disco externo o nube.
* Para restaurarla en el mismo u otro servidor VetsLAN, ve a **Respaldos BD → Recuperar / Subir Base de Datos**, selecciona el `.vetenc`, ingresa la **contraseña del archivo `.vetenc`** y tu **contraseña de `SUPERADMIN`**.

> [!IMPORTANT]
> **Responsabilidad de resguardo de claves (Conocimiento Cero):** VetsLAN nunca guarda tu Contraseña Maestra ni tu Código de Recuperación en disco ni en la base de datos. Si pierdes **ambos**, ni los desarrolladores ni el servidor podrán descifrar los datos protegidos. Imprime siempre el Código de Recuperación y conserva respaldos `.vetenc` probados.

> [!NOTE]
> **Compatibilidad con workers:** mientras la **Bóveda de Cifrado Alto** esté activa, mantén el contenedor `web` con **1 solo worker** (la configuración por defecto de `docker-compose.yml`), ya que la clave descifrada vive únicamente en la memoria RAM del proceso.

---

## 📈 Escalado: Multi-Worker, HTTPS y Migraciones

### Despliegue con múltiples workers y scheduler dedicado
Si escalas `uvicorn` a varios workers (`--workers 4`), desactiva el scheduler en proceso y levanta el servicio dedicado:
1. En `.env`, define `ENABLE_BACKUP_SCHEDULER=false`.
2. Levanta el stack incluyendo el perfil `multiworker`:
   ```bash
   docker compose --profile multiworker up --build -d
   ```

### Activación de HTTPS / TLS en Nginx
Para operar con certificados TLS (sucursales remotas, VPN o pasarelas POS):
1. Copia `nginx/nginx-https.conf.example` como `nginx/nginx-https.conf` y ajusta `server_name` y las rutas de certificados (`fullchain.pem` y `privkey.pem`).
2. Activa `HTTPS_ONLY=true` en `.env` (activa cookies `Secure` y cabecera `Strict-Transport-Security`).
3. Monta `nginx/nginx-https.conf` y la carpeta de certificados en el servicio `nginx` de `docker-compose.yml`, publicando el puerto `443` (o `8443` en Podman rootless).

### Migraciones de Base de Datos (Alembic)
Las migraciones se aplican automáticamente en el arranque (`alembic upgrade head`). También puedes ejecutarlas o inspeccionarlas manualmente dentro del contenedor:
```bash
docker compose exec web alembic history
docker compose exec web alembic current
docker compose exec web alembic upgrade head
```

### Ejecutar la suite de pruebas (`pytest`)
Para verificar la integridad del sistema en desarrollo o antes de un despliegue:
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -v
```

---

## 💡 Primer Ingreso

1. Abre el navegador en **`http://localhost:8081/login`** (o desde otra PC de la clínica usando `http://<IP-del-servidor>:8081/login`).
2. **En instalaciones nuevas:** ingresa como `admin` / `admin` (`SUPERADMIN`); el sistema te obligará a cambiar la contraseña inmediatamente.
3. **En actualizaciones desde v1.5.0 / v1.5.1:** se conservan todos tus usuarios, pacientes, historias y pagos; las nuevas tablas y columnas (`config_tarifas`, `login_intentos`, `config_boveda`, `cedula_normalizada`, `actualizado_en` y ampliación de columnas cifrables) se migran automáticamente al arrancar mediante Alembic (`0001` → `0003`).

---

## 🔄 Mantenimiento y Actualizaciones Seguras

1. **Respaldo preventivo:**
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

* **`Access denied (1045)` tras cambiar `DB_PASSWORD` en `.env`:** ejecuta `scripts/resync-credenciales.sh` y luego reinicia `web`.
* **`rootlessport cannot expose privileged port 80`:** VetsLAN publica en el puerto `8081` por defecto para compatibilidad con Podman rootless.
* **Respaldos automáticos no aparecen en `backups/`:** verifica que `APP_UID`/`APP_GID` en `.env` coincidan con `id -u` / `id -g` en el host.

---

## 📄 Licencia

Este proyecto se distribuye bajo la licencia **GNU AGPLv3**.

## 🤝 Contribuidores y Agradecimientos

* **[@nikolasribeiro](https://github.com/nikolasribeiro)** — Corrección de arranque con contraseñas UTF-8, despliegue simplificado (compatible con Podman rootless), mejoras de seguridad en auditoría/cobros y optimización de respaldos ([#1](https://github.com/Rickelodium/vet-clinica/pull/1)).

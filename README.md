# Sistema de Gestión para Clínica Veterinaria

Software web libre y gratuito para la gestión diaria de clínicas veterinarias, desarrollado con **FastAPI**, **MariaDB/MySQL**, **Jinja2** y **Docker**.

Este proyecto nace con el objetivo de facilitar el trabajo de los equipos veterinarios y ayudar a mejorar la calidad de vida de los animales, sin costos de licencia ni dependencias comerciales.

---

## ¿Por qué existen diferentes usuarios y roles?

En una clínica veterinaria trabajan personas con tareas muy distintas. Para proteger la privacidad de los datos, evitar errores accidentales y mantener un registro claro de quién hizo cada acción, **cada integrante del equipo debe ingresar con su propio usuario y contraseña**.

El sistema divide el acceso en **3 roles estrictamente separados**:

### 1. Administrador del Sistema (`SUPERADMIN`)
* **¿Quién lo usa?** El dueño de la clínica o la persona encargada de la informática.
* **¿Qué puede hacer?** Crear cuentas de usuario para el personal, asignar o cambiar sus roles (`ADMIN` o `VET`) y **restablecer contraseñas olvidadas** generando una clave temporal segura.
* **¿Qué NO ve?** No accede a la caja diaria ni a las historias clínicas. Su función es exclusivamente mantener el orden y la seguridad de las cuentas.

### 2. Personal Administrativo / Recepción (`ADMIN`)
* **¿Quién lo usa?** Recepcionistas y personal de caja o administración.
* **¿Qué puede hacer?**
  * Dar de alta nuevos propietarios (con cédula y teléfono) y sus mascotas.
  * Buscar pacientes por nombre, dueño, cédula o teléfono.
  * Gestionar cobros y renovaciones mensuales diferenciando **Socios** y **Pagos Únicos**.
  * Ver el resumen de caja (cuotas vigentes vs. vencidas) y la lista de clientes próximos a vencer (5 días o menos) para poder avisarles.
* **¿Qué NO puede hacer?** No puede ver, crear ni modificar historias clínicas ni alertas médicas. Esto garantiza que la información médica sea manejada solo por profesionales.

### 3. Médicos Veterinarios (`VET`)
* **¿Quién lo usa?** Los profesionales veterinarios que atienden en consultorio.
* **¿Qué puede hacer?**
  * Buscar pacientes y revisar su ficha médica.
  * Consultar el historial clínico de los últimos **5 años** (con opción de ver el historial completo).
  * Registrar nuevas consultas (fecha, motivo, diagnóstico, tratamiento y peso). Cada consulta queda firmada automáticamente con el nombre del veterinario que inició sesión.
  * Actualizar el recuadro de **alertas y alergias** del paciente.
* **¿Qué NO puede hacer?** No ve montos, estados de deuda ni movimientos de caja, para poder enfocarse 100% en la atención del animal.

---

## Seguridad y manejo de contraseñas

* **Encriptación:** Ninguna contraseña se guarda como texto legible en la base de datos. Todas se protegen con `bcrypt` (hash seguro).
* **Cambio obligatorio al primer ingreso:** Al instalar el sistema por primera vez (o cuando el administrador resetea una clave), el sistema obliga al usuario a elegir una contraseña personal nueva antes de poder usar el panel.
* **Recuperación de acceso:** Si un recepcionista o veterinario olvida su contraseña, el `SUPERADMIN` puede usar el botón **Resetear clave** desde el Panel de Usuarios para entregarle una clave temporal nueva.
* **Sesiones aisladas:** Al terminar el turno en una computadora compartida, cada usuario debe usar el botón de **Cerrar sesión** para que el siguiente compañero ingrese con su propia cuenta.

---

## Requisitos Previos

* Tener instalado **Docker** y **Docker Compose** en la computadora o servidor donde va a correr el sistema.

---

## Instalación paso a paso

*(No necesitas programas de programación como Visual Studio Code; alcanza con la terminal de tu sistema y cualquier editor de texto.)*

1. **Abre una terminal** (PowerShell en Windows o Terminal en Linux/Mac) y descarga el proyecto:

```bash
git clone [https://github.com/Rickelodium/vet-clinica.git](https://github.com/Rickelodium/vet-clinica.git)
cd vet-clinica
```

2. **Crea el archivo de configuración `.env`:** Dentro de la carpeta `vet-clinica` (al mismo nivel que `docker-compose.yml`), crea un archivo de texto llamado exactamente `.env` usando cualquier editor (Bloc de notas en Windows o `vim` en Linux) y pega estas líneas cambiando las contraseñas por unas propias:

```env
DB_HOST=db
DB_NAME=veterinaria
DB_USER=vet_user
DB_PASSWORD=tu_contraseña_segura
DB_ROOT_PASSWORD=otra_contraseña_segura_para_root
SECRET_KEY=una-clave-larga-y-secreta-para-las-sesiones
```

3. **Inicia el sistema con Docker:** En esa misma terminal (asegurándote de seguir dentro de la carpeta `vet-clinica`), ejecuta:

```bash
docker compose up --build -d
```

---

## Primer ingreso y puesta en marcha

1. Abre tu navegador y entra a: **`http://127.0.0.1:8000/login`**
2. Inicia sesión con las credenciales iniciales por defecto:
   * **Usuario:** `admin`
   * **Contraseña:** `admin`
3. El sistema te llevará automáticamente a la pantalla de **Cambio de Contraseña**. Elige una contraseña segura (mínimo 6 caracteres) y confírmala.
4. Una vez cambiada, entrarás al **Panel de Usuarios**. Desde allí crea una cuenta individual para cada recepcionista (rol **Administrativo**) y para cada doctor (rol **Veterinario**).
5. Cierra sesión y ya puede comenzar a trabajar todo el equipo.

---

## Cómo actualizar sin perder datos (desde v1.0.0)

Tus pacientes, pagos e historias clínicas se guardan en el volumen persistente de la base de datos y **no se borran al actualizar**. Igualmente, recomendamos hacer un respaldo rápido antes de aplicar cambios:

1. **Crea un respaldo de seguridad de la base de datos:**

```bash
docker compose exec db mariadb-dump -u root -p veterinaria > respaldo_v1.0.0.sql
```

*(Te pedirá la contraseña de `DB_ROOT_PASSWORD` definida en tu archivo `.env`.)*

2. **Descarga la nueva versión y actualiza solo la aplicación:**

```bash
git pull origin main
docker compose up --build -d
```

> [!CAUTION]
> **IMPORTANTE:** Nunca ejecutes `docker compose down -v`, ya que la opción `-v` elimina el volumen de la base de datos y borra todos los registros de la clínica.

---

## Licencia

Este proyecto está distribuido bajo la licencia **GNU AGPLv3**. Cualquier clínica puede descargarlo, instalarlo y usarlo de forma totalmente gratuita. Si alguien modifica el código para ofrecerlo como servicio a terceros, está obligado a mantener esas mejoras libres y abiertas bajo la misma licencia.

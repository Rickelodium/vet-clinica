# Sistema de Gestión para Clínica Veterinaria

Software web integral para clínicas veterinarias desarrollado con **FastAPI**, **MySQL (MariaDB)**, **Jinja2**, **Docker** y control de acceso basado en roles (**RBAC**).

## Características Principales

* **Control de Accesos y Roles:**
  * **Superadmin (`SUPERADMIN`):** Gestión exclusiva de usuarios (creación de cuentas y asignación de roles). Cambio de contraseña obligatorio al primer inicio de sesión.
  * **Administrativo (`ADMIN`):** Búsqueda de pacientes, gestión de propietarios, control de caja/pagos mensuales (Socios y Pagos Únicos) con gráfica de saldos en tiempo real y alertas de vencimiento.
  * **Veterinario (`VET`):** Gestión de historias clínicas, control de peso, tratamientos y notas de alergias de los pacientes.
* **Seguridad:** Contraseñas encriptadas con `bcrypt`, sesiones seguras cifradas (`SessionMiddleware`) y aislamiento de contenedores.

---

## Requisitos Previos

* Tener instalado **Docker** y **Docker Compose** en tu equipo.

---

## Instrucciones de Instalación y Uso

1. **Clona el repositorio o descarga el proyecto:**
   ```bash
   git clone [https://github.com/Rickelodium/vet-clinica.git](https://github.com/Rickelodium/vet-clinica.git)
   cd vet-clinica
# Notas de Lanzamiento — VetsLAN v1.5.2

**Fecha:** 2026-12-12  
**Etiqueta Git:** `v1.5.2`  
**Enfoque de la versión:** **Bóveda de Cifrado Alto (`AES-256-GCM + scrypt`), Cierre/Sellado de Base de Datos y Respaldos Portátiles Cifrados (`.vetenc`)**

---

## 🔐 Resumen Ejecutivo

La versión **v1.5.2** incorpora una capa completa de **cifrado de grado alto controlado exclusivamente por el `SUPERADMIN`**, permitiendo:
1. **Cifrar los datos sensibles en MariaDB en vivo** con la contraseña maestra que el `SUPERADMIN` elija cuando quiera.
2. **Cerrar / Sellar la base de datos al instante** (borrando la llave de la RAM) para bloquear toda operación de `ADMIN` y `VET` hasta volver a abrirla.
3. **Generar, guardar y restaurar respaldos portátiles cifrados (`.vetenc`)** comprimidos y autenticados con `AES-256-GCM + scrypt`.

Todo se mantiene **100% retrocompatible** con instalaciones anteriores (`v1.5.0` y `v1.5.1`): las clínicas que no activen la bóveda siguen operando exactamente igual sin cambios obligatorios.

---

## ✨ Novedades Detalladas

### 1. Bóveda de Cifrado Alto y Cierre de Base (`/admin/boveda`)
* **Botón dedicado "🔐 Cifrado Alto" en `SUPERADMIN`:** Acceso directo en `/admin/usuarios` y `/admin/respaldos` con indicador de estado en tiempo real (`Cifrado Alto`, `Abierta` o `🔒 Bóveda CERRADA`) y alerta destacada cuando la clínica está sellada.
* **Arquitectura criptográfica (*Envelope Encryption*):**
  * **DEK (Data Encryption Key):** clave aleatoria de **256 bits** que cifra cada valor sensible con **AES-256-GCM** y **nonce aleatorio de 96 bits** (prefijo `ENCv1:`), detectando cualquier alteración de datos.
  * **Derivación resistente a fuerza bruta:** `scrypt` (`N=65536`, `r=8`, `p=1` — 64 MiB por intento) con salt aleatorio independiente de 128 bits.
  * **Conocimiento cero en disco:** la contraseña maestra, el código de recuperación y la DEK descifrada **nunca se escriben en disco, base de datos ni `.env`**; la DEK reside exclusivamente en RAM mientras la bóveda está abierta.
* **Tablas y campos protegidos en MariaDB:**
  * `propietarios`: `nombre_completo`, `cedula`, `telefono` + **Blind Index HMAC-SHA256** (`BIv1:...`) en `cedula_normalizada` (preserva unicidad `UNIQUE` y búsqueda exacta de C.I. sin exponer el documento en claro).
  * `pacientes`: `nombre`, `especie`, `raza`, `alergias_notas`.
  * `historias_clinicas`: `motivo`, `diagnostico`, `tratamiento`, `alimento_racion`.
  * `suministros_medicamentos`: `medicamento`, `cantidad`.
  * `pagos_planes`: `detalle`.
  * `auditoria_logs`: `detalle` (los eventos con bóveda sellada siguen auditándose y los detalles cifrados muestran aviso hasta desbloquear).
* **Código de Recuperación imprimible de emergencia (160 bits):**
  * Generado con alfabeto Base32 sin caracteres ambiguos (`VETS-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX`).
  * Mostrado **una sola vez** tras activar o rotar recuperación en pantalla imprimible dedicada (`/admin/boveda/activar`), nunca guardado en el servidor ni en cookies.
* **Cierre instantáneo y arranque seguro:**
  * El botón **🔒 Cerrar / Sellar Base Ahora** sobrescribe y borra la DEK de la RAM inmediatamente.
  * Cualquier acceso de `ADMIN` o `VET` recibe `HTTP 503` con pantalla informativa (`boveda_sellada.html`).
  * Tras reinicios del servidor o cortes de energía, VetsLAN **siempre arranca sellado** si la bóveda estaba activa.
  * El desbloqueo aplica *rate limiting* persistente en BD (`__boveda__`) y trazabilidad completa en auditoría (`BOVEDA_ACTIVAR`, `BOVEDA_SELLAR`, `BOVEDA_DESBLOQUEAR`, `BOVEDA_DESBLOQUEAR_FALLO`, `BOVEDA_CAMBIAR_CLAVE`, `BOVEDA_DESACTIVAR`).
* **Rotación y desactivación:**
  * Cambio instantáneo de contraseña maestra sin necesidad de re-cifrar filas (re-envuelve la DEK), con opción de rotar el Código de Recuperación.
  * Zona avanzada para descifrar toda la base a texto plano y desactivar la bóveda con doble verificación (`SUPERADMIN` + clave de bóveda/recuperación).

### 2. Respaldos Portátiles Cifrados (`.vetenc`)
* Nuevo formato binario autenticado `VETSENC1` (`zlib` + `AES-256-GCM` + `scrypt` + cabecera JSON autenticada como AAD).
* Descarga directa (`.vetenc`) o guardado atómico en `backups/` desde `/admin/respaldos` y `/admin/boveda`, con cualquier contraseña elegida en el momento.
* Restauración unificada para `.sql` y `.vetenc` (tanto subiendo archivo como desde los archivos listados en el servidor), sellando automáticamente la memoria RAM de la bóveda al concluir la restauración.

### 3. Base de Datos, Seguridad y Pruebas
* **Migración Alembic `0003_v1_5_2_boveda_cifrado`:** crea `config_boveda` y amplía columnas sensibles (`TEXT` / `MEDIUMTEXT` / `VARCHAR(255/512/80)`) automáticamente en el arranque.
* **CSP estricta garantizada:** todas las plantillas nuevas (`admin_boveda.html`, `admin_boveda_recovery.html`, `boveda_sellada.html`) cumplen 100% con `script-src 'self'; style-src 'self'` sin código inline.
* **38/38 tests `pytest` aprobados**, incluyendo 12 pruebas específicas de criptografía, blind index, `.vetenc`, bloqueo `503`, cifrado transparente, ciclo de vida completo y auditoría CSP de todas las plantillas.

---

## 🔄 Cómo Actualizar desde v1.5.0 / v1.5.1

```bash
# 1. Respaldo preventivo recomendado
docker compose exec db sh -c 'mariadb-dump -u root -p"$MARIADB_ROOT_PASSWORD" veterinaria' > respaldo_pre_1_5_2.sql

# 2. Actualizar código y reconstruir
git pull origin main
docker compose up --build -d
```

Al arrancar, las migraciones Alembic (`0003_v1_5_2_boveda_cifrado`) se aplican automáticamente sin pérdida de datos.

---

## ⚠️ Aviso de Responsabilidad para Administradores

* **Imprime y resguarda el Código de Recuperación:** la Bóveda opera bajo el principio de **conocimiento cero**. Si se pierden simultáneamente la Contraseña Maestra y el Código de Recuperación, **los datos cifrados son matemáticamente irrecuperables**.
* **Usa 1 worker en `web` cuando la bóveda esté activa:** como la llave vive exclusivamente en memoria RAM, mantén la configuración por defecto de 1 worker en `docker-compose.yml`.

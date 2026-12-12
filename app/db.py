"""Pool de conexiones MariaDB, bloqueos distribuidos e inicialización/migración del esquema."""

from __future__ import annotations

import os
import queue
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import bcrypt
import pymysql

from app.config import ALEMBIC_INI, BACKUP_DIR, BOVEDA_PREFIJO, SCHEMA_FILE, logger
from app.services.planes import normalizar_cedula


def _password_db() -> bytes:
    """Devuelve la contraseña de la BD como bytes UTF-8.

    pymysql codifica `str` como latin-1 mientras MariaDB almacena según el charset
    de conexión (utf8mb4). Pasar bytes UTF-8 evita errores 1045 con acentos o 'ñ'.
    """
    password = os.getenv("DB_PASSWORD", "")
    if isinstance(password, str):
        return password.encode("utf-8")
    return password


class PoolConexionesMySQL:
    """Pool liviano y thread-safe sobre PyMySQL."""

    def __init__(self, max_size: int = 16, max_intentos: int = 15, espera_inicial: float = 2.0):
        self._max_size = max_size
        self._max_intentos = max_intentos
        self._espera_inicial = espera_inicial
        self._pool: queue.LifoQueue[pymysql.connections.Connection] = queue.LifoQueue(maxsize=max_size)

    def _crear_conexion(self) -> pymysql.connections.Connection:
        ultimo_error: Optional[Exception] = None
        for intento in range(1, self._max_intentos + 1):
            try:
                return pymysql.connect(
                    host=os.getenv("DB_HOST", "db"),
                    port=int(os.getenv("DB_PORT", "3306")),
                    user=os.getenv("DB_USER"),
                    password=_password_db(),
                    database=os.getenv("DB_NAME"),
                    charset="utf8mb4",
                    cursorclass=pymysql.cursors.DictCursor,
                    connect_timeout=10,
                    read_timeout=60,
                    write_timeout=60,
                    autocommit=False,
                )
            except pymysql.err.OperationalError as exc:
                ultimo_error = exc
                codigo = exc.args[0] if exc.args else None
                if codigo == 1045:
                    raise RuntimeError(
                        "Acceso denegado (1045) a la base de datos para el usuario "
                        f"'{os.getenv('DB_USER', '?')}'. La contraseña del archivo .env "
                        "no coincide con la guardada en el volumen existente.\n"
                        "Solución: ejecuta  scripts/resync-credenciales.sh  para "
                        "re-sincronizarla, o verifica que DB_PASSWORD en .env sea la "
                        "misma que se usó al crear el volumen por primera vez."
                    ) from exc
                logger.warning(
                    "Conexión a la BD fallida (intento %d/%d): %s",
                    intento,
                    self._max_intentos,
                    exc,
                )
                time.sleep(min(self._espera_inicial * intento, 10))
        raise RuntimeError(
            f"No se pudo conectar con la base de datos tras {self._max_intentos} intentos: {ultimo_error}"
        )

    def adquirir(self) -> pymysql.connections.Connection:
        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                return self._crear_conexion()
            try:
                conn.ping(reconnect=True)
                return conn
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass

    def devolver(self, conn: pymysql.connections.Connection, rota: bool = False) -> None:
        if rota or not getattr(conn, "open", False):
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            conn.rollback()
            self._pool.put_nowait(conn)
        except queue.Full:
            try:
                conn.close()
            except Exception:
                pass
        except Exception:
            try:
                conn.close()
            except Exception:
                pass

    def cerrar_todas(self) -> None:
        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                break
            try:
                conn.close()
            except Exception:
                pass


_db_pool = PoolConexionesMySQL(max_size=int(os.getenv("DB_POOL_SIZE", "16")))


@contextmanager
def obtener_conexion() -> Iterator[pymysql.connections.Connection]:
    conn = _db_pool.adquirir()
    rota = False
    try:
        yield conn
    except Exception:
        rota = True
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        _db_pool.devolver(conn, rota=rota)


@contextmanager
def bloqueo_distribuido(nombre_lock: str, timeout_segundos: int = 0) -> Iterator[bool]:
    """Adquiere un advisory lock en MariaDB seguro entre múltiples workers/contenedores."""
    conn = _db_pool._crear_conexion()
    adquirido = False
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT GET_LOCK(%s, %s) AS ok", (nombre_lock, int(timeout_segundos)))
            fila = cursor.fetchone()
            adquirido = bool(fila and fila.get("ok") == 1)
        yield adquirido
    finally:
        if adquirido:
            try:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT RELEASE_LOCK(%s)", (nombre_lock,))
            except Exception:
                logger.warning("No se pudo liberar el bloqueo distribuido '%s'", nombre_lock)
        try:
            conn.close()
        except Exception:
            pass


def columna_existe(cursor, tabla: str, columna: str) -> bool:
    cursor.execute(
        """SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s LIMIT 1""",
        (tabla, columna),
    )
    return cursor.fetchone() is not None


def indice_existe(cursor, tabla: str, indice: str) -> bool:
    cursor.execute(
        """SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND INDEX_NAME = %s LIMIT 1""",
        (tabla, indice),
    )
    return cursor.fetchone() is not None


def tipo_columna(cursor, tabla: str, columna: str) -> str:
    cursor.execute(
        """SELECT DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s LIMIT 1""",
        (tabla, columna),
    )
    fila = cursor.fetchone()
    return str(fila["DATA_TYPE"]).lower() if fila else ""


def _ejecutar_script_sql(cursor, ruta: Path) -> int:
    if not ruta.is_file():
        logger.warning("No se encontró el script SQL %s", ruta)
        return 0
    texto = ruta.read_text(encoding="utf-8")
    lineas = [
        linea.split("--", 1)[0] if linea.lstrip().startswith("--") else linea
        for linea in texto.splitlines()
    ]
    ejecutadas = 0
    for bloque in "\n".join(lineas).split(";"):
        sentencia = bloque.strip()
        if not sentencia:
            continue
        cursor.execute(sentencia)
        ejecutadas += 1
    return ejecutadas


def _info_columna(cursor, tabla: str, columna: str) -> tuple[str, int]:
    cursor.execute(
        """SELECT DATA_TYPE, COALESCE(CHARACTER_MAXIMUM_LENGTH, 0) AS max_len
           FROM INFORMATION_SCHEMA.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s LIMIT 1""",
        (tabla, columna),
    )
    fila = cursor.fetchone()
    if not fila:
        return "", 0
    return str(fila["DATA_TYPE"]).lower(), int(fila["max_len"] or 0)


def _asegurar_columnas_cifrado(cursor) -> None:
    """Garantiza que las columnas sensibles tengan capacidad para ciphertexts AES-256-GCM y blind indexes."""
    ampliaciones = [
        ("propietarios", "nombre_completo", "text", 0, "ALTER TABLE propietarios MODIFY COLUMN nombre_completo TEXT NOT NULL"),
        ("propietarios", "cedula", "varchar", 255, "ALTER TABLE propietarios MODIFY COLUMN cedula VARCHAR(255) NOT NULL"),
        ("propietarios", "cedula_normalizada", "varchar", 80, "ALTER TABLE propietarios MODIFY COLUMN cedula_normalizada VARCHAR(80) NULL"),
        ("propietarios", "telefono", "varchar", 255, "ALTER TABLE propietarios MODIFY COLUMN telefono VARCHAR(255) NOT NULL"),
        ("pacientes", "nombre", "varchar", 512, "ALTER TABLE pacientes MODIFY COLUMN nombre VARCHAR(512) NOT NULL"),
        ("pacientes", "especie", "varchar", 255, "ALTER TABLE pacientes MODIFY COLUMN especie VARCHAR(255) NOT NULL"),
        ("pacientes", "raza", "varchar", 512, "ALTER TABLE pacientes MODIFY COLUMN raza VARCHAR(512) DEFAULT 'Mestizo'"),
        ("pacientes", "alergias_notas", "text", 0, "ALTER TABLE pacientes MODIFY COLUMN alergias_notas TEXT NULL"),
        ("historias_clinicas", "motivo", "text", 0, "ALTER TABLE historias_clinicas MODIFY COLUMN motivo TEXT NOT NULL"),
        ("historias_clinicas", "diagnostico", "mediumtext", 0, "ALTER TABLE historias_clinicas MODIFY COLUMN diagnostico MEDIUMTEXT NOT NULL"),
        ("historias_clinicas", "tratamiento", "mediumtext", 0, "ALTER TABLE historias_clinicas MODIFY COLUMN tratamiento MEDIUMTEXT NOT NULL"),
        ("historias_clinicas", "alimento_racion", "text", 0, "ALTER TABLE historias_clinicas MODIFY COLUMN alimento_racion TEXT NULL"),
        ("suministros_medicamentos", "medicamento", "text", 0, "ALTER TABLE suministros_medicamentos MODIFY COLUMN medicamento TEXT NOT NULL"),
        ("suministros_medicamentos", "cantidad", "varchar", 512, "ALTER TABLE suministros_medicamentos MODIFY COLUMN cantidad VARCHAR(512) NOT NULL"),
        ("pagos_planes", "detalle", "text", 0, "ALTER TABLE pagos_planes MODIFY COLUMN detalle TEXT NULL"),
        ("auditoria_logs", "detalle", "mediumtext", 0, "ALTER TABLE auditoria_logs MODIFY COLUMN detalle MEDIUMTEXT NOT NULL"),
    ]
    for tabla, col, tipo_obj, min_len, ddl in ampliaciones:
        tipo_actual, len_actual = _info_columna(cursor, tabla, col)
        if not tipo_actual:
            continue
        if tipo_obj == "mediumtext" and tipo_actual != "mediumtext":
            cursor.execute(ddl)
        elif tipo_obj == "text" and tipo_actual not in ("text", "mediumtext", "longtext"):
            cursor.execute(ddl)
        elif tipo_obj == "varchar" and tipo_actual == "varchar" and len_actual < min_len:
            cursor.execute(ddl)


def _poblar_cedulas_normalizadas(cursor) -> None:
    """Rellena cedula_normalizada y asegura unicidad sin fallar ante datos heredados duplicados."""
    if not columna_existe(cursor, "propietarios", "cedula_normalizada"):
        cursor.execute("ALTER TABLE propietarios ADD COLUMN cedula_normalizada VARCHAR(80) NULL AFTER cedula")

    cursor.execute("SELECT id, cedula FROM propietarios WHERE cedula_normalizada IS NULL OR cedula_normalizada = ''")
    pendientes = cursor.fetchall()
    if pendientes:
        cursor.execute("SELECT cedula_normalizada FROM propietarios WHERE cedula_normalizada IS NOT NULL AND cedula_normalizada != ''")
        existentes = {row["cedula_normalizada"] for row in cursor.fetchall()}
        for fila in pendientes:
            ced_val = str(fila["cedula"] or "")
            if ced_val.startswith(BOVEDA_PREFIJO):
                continue
            norm = normalizar_cedula(ced_val)
            if not norm:
                continue
            if norm in existentes:
                logger.warning(
                    "Se detectó C.I. normalizada duplicada ('%s') en propietario #%s; "
                    "se omitió asignar cedula_normalizada para evitar fallo de migración.",
                    norm,
                    fila["id"],
                )
                continue
            cursor.execute(
                "UPDATE propietarios SET cedula_normalizada = %s WHERE id = %s",
                (norm, fila["id"]),
            )
            existentes.add(norm)

    if not indice_existe(cursor, "propietarios", "uq_propietario_cedula_norm"):
        cursor.execute(
            """SELECT cedula_normalizada FROM propietarios
               WHERE cedula_normalizada IS NOT NULL AND cedula_normalizada != ''
               GROUP BY cedula_normalizada HAVING COUNT(*) > 1 LIMIT 1"""
        )
        if not cursor.fetchone():
            cursor.execute(
                "ALTER TABLE propietarios ADD UNIQUE INDEX uq_propietario_cedula_norm (cedula_normalizada)"
            )
        else:
            logger.warning(
                "Existen cédulas normalizadas duplicadas en `propietarios`; "
                "no se creó índice UNIQUE automático hasta depurar duplicados."
            )


def ejecutar_migraciones_alembic() -> None:
    """Ejecuta `alembic upgrade head` si Alembic está configurado y disponible."""
    if not ALEMBIC_INI.is_file():
        return
    try:
        from alembic import command
        from alembic.config import Config
    except ImportError:
        logger.debug("Alembic no disponible en este entorno; se usará inicialización idempotente directa.")
        return

    try:
        cfg = Config(str(ALEMBIC_INI))
        cfg.set_main_option("script_location", str(ALEMBIC_INI.parent / "alembic"))
        command.upgrade(cfg, "head")
        logger.info("Migraciones Alembic verificadas (head).")
    except Exception:
        logger.exception("Advertencia ejecutando migraciones Alembic; se continuará con verificación idempotente.")


def _hash_password_inicial(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def inicializar_base_datos() -> None:
    """Verifica esquema base, ejecuta migraciones Alembic e inicializa registros obligatorios."""
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
    except OSError as exc:
        logger.warning("No se pudo crear/verificar BACKUP_DIR (%s): %s", BACKUP_DIR, exc)

    # 1. Aplicar esquema base idempotente
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            ejecutadas = _ejecutar_script_sql(cursor, SCHEMA_FILE)
            if ejecutadas:
                logger.info("Esquema base verificado (%d sentencias).", ejecutadas)
        conn.commit()

    # 2. Aplicar migraciones versionadas con Alembic (bloqueo distribuido entre workers)
    with bloqueo_distribuido("vetslan_migrations", timeout_segundos=30):
        ejecutar_migraciones_alembic()

        # 3. Verificación idempotente de compatibilidad con respaldos heredados (v1.0 - v1.5.0)
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                if tipo_columna(cursor, "usuarios", "rol") != "varchar":
                    cursor.execute("ALTER TABLE usuarios MODIFY COLUMN rol VARCHAR(20) NOT NULL")

                if tipo_columna(cursor, "propietarios", "tipo_cliente") != "varchar":
                    cursor.execute(
                        "ALTER TABLE propietarios MODIFY COLUMN tipo_cliente VARCHAR(30) NOT NULL DEFAULT 'PAGO_UNICO'"
                    )

                if not columna_existe(cursor, "propietarios", "fecha_alta_socio"):
                    cursor.execute("ALTER TABLE propietarios ADD COLUMN fecha_alta_socio DATE NULL")
                    cursor.execute(
                        """UPDATE propietarios
                           SET fecha_alta_socio = COALESCE(DATE(creado_en), fecha_ultimo_pago)
                           WHERE tipo_cliente != 'PAGO_UNICO' AND fecha_alta_socio IS NULL"""
                    )

                if not columna_existe(cursor, "propietarios", "sin_carencia"):
                    cursor.execute("ALTER TABLE propietarios ADD COLUMN sin_carencia TINYINT(1) NOT NULL DEFAULT 0")
                    cursor.execute("UPDATE propietarios SET sin_carencia = 1 WHERE tipo_cliente != 'PAGO_UNICO'")

                _asegurar_columnas_cifrado(cursor)
                _poblar_cedulas_normalizadas(cursor)

                if not columna_existe(cursor, "usuarios", "debe_cambiar_password"):
                    cursor.execute("ALTER TABLE usuarios ADD COLUMN debe_cambiar_password TINYINT(1) NOT NULL DEFAULT 0")

                if not columna_existe(cursor, "historias_clinicas", "alimento_racion"):
                    cursor.execute("ALTER TABLE historias_clinicas ADD COLUMN alimento_racion VARCHAR(255) NULL")

                if not indice_existe(cursor, "propietarios", "idx_fecha_ultimo_pago"):
                    cursor.execute("ALTER TABLE propietarios ADD INDEX idx_fecha_ultimo_pago (fecha_ultimo_pago)")

                if not columna_existe(cursor, "suministros_medicamentos", "origen"):
                    cursor.execute(
                        "ALTER TABLE suministros_medicamentos ADD COLUMN origen VARCHAR(20) NOT NULL DEFAULT 'CONSULTORIO'"
                    )
                if not columna_existe(cursor, "suministros_medicamentos", "precio_lista"):
                    cursor.execute("ALTER TABLE suministros_medicamentos ADD COLUMN precio_lista DECIMAL(10,2) NULL")
                if not columna_existe(cursor, "suministros_medicamentos", "descuento_pct"):
                    cursor.execute(
                        "ALTER TABLE suministros_medicamentos ADD COLUMN descuento_pct INT NOT NULL DEFAULT 0"
                    )
                if not columna_existe(cursor, "suministros_medicamentos", "descuento_monto"):
                    cursor.execute(
                        "ALTER TABLE suministros_medicamentos ADD COLUMN descuento_monto DECIMAL(10,2) NOT NULL DEFAULT 0.00"
                    )
                if not columna_existe(cursor, "suministros_medicamentos", "actualizado_en"):
                    cursor.execute(
                        "ALTER TABLE suministros_medicamentos ADD COLUMN actualizado_en DATETIME NULL AFTER fecha_cobro"
                    )
                if not indice_existe(cursor, "suministros_medicamentos", "idx_paciente_estado_fecha"):
                    cursor.execute(
                        "ALTER TABLE suministros_medicamentos ADD INDEX idx_paciente_estado_fecha (paciente_id, estado, fecha_suministro)"
                    )

                if not columna_existe(cursor, "auditoria_logs", "equipo"):
                    cursor.execute("ALTER TABLE auditoria_logs ADD COLUMN equipo VARCHAR(120) NULL")

                cursor.execute(
                    "INSERT IGNORE INTO config_respaldos (id, activo, frecuencia, hora_programada) VALUES (1, 0, 'DIARIO', '23:00')"
                )
                cursor.execute(
                    """INSERT IGNORE INTO config_tarifas (
                        id, precio_pago_unico, precio_matricula, precio_socio_mensual,
                        descuento_socio_anual_pct, descuento_socio_tienda_pct,
                        descuento_anual_cirugia_pct, descuento_anual_urgencia_pct,
                        dias_cobertura_mensual, dias_cobertura_anual, dias_tolerancia_anual,
                        dias_baja_impago, dias_carencia_socio, permanencia_minima_meses,
                        dia_tolerancia_mes_siguiente
                    ) VALUES (1, 1600.00, 1600.00, 450.00, 20, 10, 15, 50, 30, 365, 15, 60, 30, 6, 15)"""
                )

                cursor.execute("INSERT IGNORE INTO config_boveda (id, activa, sellada) VALUES (1, 0, 0)")

                # Garantizar existencia de al menos un SUPERADMIN
                cursor.execute("SELECT id FROM usuarios WHERE rol = 'SUPERADMIN' LIMIT 1")
                if not cursor.fetchone():
                    cursor.execute("SELECT id FROM usuarios WHERE username = 'admin' LIMIT 1")
                    existente = cursor.fetchone()
                    if existente:
                        cursor.execute(
                            """UPDATE usuarios
                               SET password_hash = %s, rol = 'SUPERADMIN', activo = 1, debe_cambiar_password = 1
                               WHERE id = %s""",
                            (_hash_password_inicial("admin"), existente["id"]),
                        )
                    else:
                        cursor.execute(
                            """INSERT INTO usuarios (username, password_hash, nombre_completo, rol, activo, debe_cambiar_password)
                               VALUES (%s, %s, %s, %s, 1, 1)""",
                            ("admin", _hash_password_inicial("admin"), "Administrador del Sistema", "SUPERADMIN"),
                        )
            conn.commit()

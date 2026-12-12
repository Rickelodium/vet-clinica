"""Respaldos consistentes en streaming, validación SQL y restauración con recuperación preventiva."""

from __future__ import annotations

import asyncio
import calendar
import os
import re
from datetime import datetime
from typing import Iterator, Optional

import pymysql

from app.config import (
    BACKUP_DIR,
    SQL_BLOQUEADO_RE,
    TABLAS_CLAVE_VETSLAN,
    logger,
)
from app.db import (
    _db_pool,
    bloqueo_distribuido,
    inicializar_base_datos,
    obtener_conexion,
)
from app.services.boveda import (
    boveda_activa,
    cifrar_respaldo_bytes,
    descifrar_respaldo_bytes,
    sellar_en_memoria,
    sincronizar_estado_boveda_inicio,
)
from app.services.tarifas import invalidar_cache_tarifas


def _escapar_identificador(nombre: str) -> str:
    return "`" + nombre.replace("`", "``") + "`"


def generar_sql_respaldo_chunks(batch_size: int = 200) -> Iterator[str]:
    """Genera un volcado SQL consistente por chunks para no saturar la RAM."""
    yield f"-- Respaldo VetsLAN generado el {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
    yield "SET NAMES utf8mb4;\n"
    yield "SET FOREIGN_KEY_CHECKS=0;\n\n"

    conn = _db_pool._crear_conexion()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            cursor.execute("SHOW FULL TABLES WHERE Table_type = 'BASE TABLE'")
            tablas = [list(r.values())[0] for r in cursor.fetchall()]

            for tabla in tablas:
                t_esc = _escapar_identificador(tabla)
                cursor.execute(f"SHOW CREATE TABLE {t_esc}")
                create_sql = cursor.fetchone()["Create Table"]
                yield f"DROP TABLE IF EXISTS {t_esc};\n"
                yield f"{create_sql};\n"

                with conn.cursor(pymysql.cursors.SSDictCursor) as ss_cursor:
                    ss_cursor.execute(f"SELECT * FROM {t_esc}")
                    lote = []
                    cols_sql = None
                    for fila in ss_cursor:
                        if cols_sql is None:
                            cols_sql = ", ".join(_escapar_identificador(c) for c in fila.keys())
                        vals_sql = ", ".join(conn.escape(v) for v in fila.values())
                        lote.append(f"({vals_sql})")
                        if len(lote) >= batch_size:
                            yield f"INSERT INTO {t_esc} ({cols_sql}) VALUES\n" + ",\n".join(lote) + ";\n"
                            lote.clear()
                    if lote and cols_sql is not None:
                        yield f"INSERT INTO {t_esc} ({cols_sql}) VALUES\n" + ",\n".join(lote) + ";\n"
                yield "\n"
        conn.commit()
    finally:
        conn.close()

    yield "SET FOREIGN_KEY_CHECKS=1;\n"


def iterar_sentencias_sql(contenido: str) -> Iterator[str]:
    """Divide un volcado .sql en sentencias respetando comillas, backticks, escapes y comentarios."""
    buf: list[str] = []
    i = 0
    n = len(contenido)
    en_comilla: Optional[str] = None

    while i < n:
        ch = contenido[i]

        if en_comilla is not None:
            buf.append(ch)
            if ch == "\\" and en_comilla != "`" and i + 1 < n:
                i += 1
                buf.append(contenido[i])
            elif ch == en_comilla:
                if i + 1 < n and contenido[i + 1] == en_comilla:
                    i += 1
                    buf.append(contenido[i])
                else:
                    en_comilla = None
            i += 1
            continue

        if ch == "-" and i + 1 < n and contenido[i + 1] == "-" and (i + 2 == n or contenido[i + 2] in " \t\r\n"):
            while i < n and contenido[i] != "\n":
                i += 1
            continue

        if ch == "#":
            while i < n and contenido[i] != "\n":
                i += 1
            continue

        if ch == "/" and i + 1 < n and contenido[i + 1] == "*":
            es_condicional = i + 2 < n and contenido[i + 2] == "!"
            fin = contenido.find("*/", i + 2)
            if fin == -1:
                if es_condicional:
                    buf.append(contenido[i:])
                break
            if es_condicional:
                buf.append(contenido[i : fin + 2])
            i = fin + 2
            continue

        if ch in ("'", '"', "`"):
            en_comilla = ch
            buf.append(ch)
            i += 1
            continue

        if ch == ";":
            stmt = "".join(buf).strip()
            buf.clear()
            if stmt:
                yield stmt
            i += 1
            continue

        buf.append(ch)
        i += 1

    resto = "".join(buf).strip()
    if resto:
        yield resto


def sql_sin_cadenas(stmt: str) -> str:
    """Reemplaza literales entre comillas simples/dobles por espacios para inspección segura."""
    out: list[str] = []
    i = 0
    n = len(stmt)
    en_comilla: Optional[str] = None
    while i < n:
        ch = stmt[i]
        if en_comilla is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == en_comilla:
                if i + 1 < n and stmt[i + 1] == en_comilla:
                    i += 2
                    continue
                en_comilla = None
            i += 1
            continue
        if ch in ("'", '"'):
            en_comilla = ch
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def validar_y_parsear_respaldo_sql(contenido_sql: str) -> list[str]:
    sentencias = list(iterar_sentencias_sql(contenido_sql))
    if not sentencias:
        raise ValueError("El archivo .sql está vacío o no contiene sentencias válidas.")

    tablas_encontradas: set[str] = set()
    for stmt in sentencias:
        limpia = sql_sin_cadenas(stmt)
        if SQL_BLOQUEADO_RE.search(limpia):
            raise ValueError("El archivo contiene comandos SQL restringidos por seguridad.")
        if re.match(r"^\s*USE\s+", limpia, re.IGNORECASE):
            raise ValueError("El archivo no puede cambiar de base de datos (USE no permitido).")
        limpia_low = limpia.lower()
        for tabla in TABLAS_CLAVE_VETSLAN:
            if (
                f"table `{tabla}`" in limpia_low
                or f"table {tabla}" in limpia_low
                or f"into `{tabla}`" in limpia_low
                or f"into {tabla}" in limpia_low
            ):
                tablas_encontradas.add(tabla)

    if not tablas_encontradas:
        raise ValueError(
            "El archivo no parece ser un respaldo válido de VetsLAN "
            "(no se detectaron tablas principales como usuarios, propietarios o pacientes)."
        )
    return sentencias


def generar_respaldo_cifrado_bytes_sync(password: str) -> bytes:
    """Genera un volcado SQL consistente y lo devuelve comprimido y cifrado (.vetenc)."""
    sql_texto = "".join(generar_sql_respaldo_chunks())
    return cifrar_respaldo_bytes(
        sql_texto.encode("utf-8"),
        password,
        vault_encrypted_db=boveda_activa(),
    )


def guardar_respaldo_cifrado_sync(password: str, prefijo: str = "respaldo_cifrado") -> str:
    """Genera y guarda en BACKUP_DIR un respaldo cifrado .vetenc de forma atómica."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    nombre_archivo = f"{prefijo}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.vetenc"
    ruta_final = os.path.join(BACKUP_DIR, nombre_archivo)
    ruta_tmp = f"{ruta_final}.tmp"
    datos_cifrados = generar_respaldo_cifrado_bytes_sync(password)
    try:
        with open(ruta_tmp, "wb") as f:
            f.write(datos_cifrados)
        os.replace(ruta_tmp, ruta_final)
    except Exception:
        if os.path.exists(ruta_tmp):
            try:
                os.remove(ruta_tmp)
            except OSError:
                pass
        raise
    return nombre_archivo


def restaurar_respaldo_cifrado_sync(datos_cifrados: bytes, password: str) -> tuple[int, str]:
    """Descifra un archivo .vetenc con la contraseña dada y restaura la base de datos."""
    sql_bytes, _meta = descifrar_respaldo_bytes(datos_cifrados, password)
    try:
        contenido_sql = sql_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("El respaldo descifrado no contiene SQL UTF-8 válido.") from exc
    return restaurar_base_datos_sync(contenido_sql)


def guardar_respaldo_preventivo_sync() -> str:
    """Crea una copia de seguridad automática en BACKUP_DIR antes de restaurar."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    nombre_archivo = f"respaldo_pre_restauracion_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sql"
    ruta_final = os.path.join(BACKUP_DIR, nombre_archivo)
    ruta_tmp = f"{ruta_final}.tmp"
    try:
        with open(ruta_tmp, "w", encoding="utf-8") as f:
            for chunk in generar_sql_respaldo_chunks():
                f.write(chunk)
        os.replace(ruta_tmp, ruta_final)
    except Exception:
        if os.path.exists(ruta_tmp):
            try:
                os.remove(ruta_tmp)
            except OSError:
                pass
        raise
    return nombre_archivo


def _ejecutar_lote_sentencias(sentencias: list[str]) -> int:
    conn = _db_pool._crear_conexion()
    ejecutadas = 0
    try:
        with conn.cursor() as cursor:
            cursor.execute("SET FOREIGN_KEY_CHECKS=0")
            for idx, stmt in enumerate(sentencias, start=1):
                try:
                    cursor.execute(stmt)
                    ejecutadas += 1
                except Exception as exc:
                    raise RuntimeError(f"Error en sentencia SQL #{idx}: {exc}") from exc
            cursor.execute("SET FOREIGN_KEY_CHECKS=1")
        conn.commit()
        return ejecutadas
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            with conn.cursor() as cursor:
                cursor.execute("SET FOREIGN_KEY_CHECKS=1")
            conn.commit()
        except Exception:
            pass
        conn.close()


def _intentar_recuperar_desde_preventivo(nombre_preventivo: str) -> bool:
    """En MariaDB, DDL (DROP/CREATE TABLE) hace commit implícito.

    Si una restauración falla a mitad de camino, re-aplicamos la copia preventiva
    recién generada para devolver la base de datos a su estado consistente previo.
    """
    ruta = os.path.join(BACKUP_DIR, nombre_preventivo)
    try:
        with open(ruta, "r", encoding="utf-8-sig") as f:
            prev_sql = f.read()
        prev_stmts = list(iterar_sentencias_sql(prev_sql))
        if not prev_stmts:
            return False
        _ejecutar_lote_sentencias(prev_stmts)
        _db_pool.cerrar_todas()
        inicializar_base_datos()
        invalidar_cache_tarifas()
        logger.info("Recuperación automática exitosa desde copia preventiva '%s'.", nombre_preventivo)
        return True
    except Exception:
        logger.exception("Fallo en recuperación automática desde copia preventiva '%s'.", nombre_preventivo)
        return False


def restaurar_base_datos_sync(contenido_sql: str) -> tuple[int, str]:
    """Valida el volcado, toma copia preventiva, restaura y recupera automáticamente ante fallo parcial."""
    sentencias = validar_y_parsear_respaldo_sql(contenido_sql)

    with bloqueo_distribuido("vetslan_restore", timeout_segundos=0) as adquirido:
        if not adquirido:
            raise RuntimeError("Ya hay una restauración de base de datos en curso. Espera a que finalice.")

        respaldo_previo = guardar_respaldo_preventivo_sync()
        try:
            ejecutadas = _ejecutar_lote_sentencias(sentencias)
        except Exception as exc_original:
            _db_pool.cerrar_todas()
            recuperado = _intentar_recuperar_desde_preventivo(respaldo_previo)
            if recuperado:
                raise RuntimeError(
                    f"{exc_original}. Se revirtió automáticamente al estado anterior usando '{respaldo_previo}'."
                ) from exc_original
            raise RuntimeError(
                f"{exc_original}. No se pudo revertir automáticamente; restaura manualmente '{respaldo_previo}'."
            ) from exc_original
        finally:
            _db_pool.cerrar_todas()

        # Re-ejecutar migraciones por si el respaldo restaurado era de una versión anterior
        inicializar_base_datos()
        # Seguridad: limpiar cualquier DEK previa en RAM y sincronizar estado de bóveda restaurado
        sellar_en_memoria()
        sincronizar_estado_boveda_inicio()
        invalidar_cache_tarifas()
        return ejecutadas, respaldo_previo


def ejecutar_respaldo_programado_sync() -> bool:
    """Verifica calendario y ejecuta respaldo automático protegido por lock distribuido."""
    with bloqueo_distribuido("vetslan_backup_scheduler", timeout_segundos=0) as adquirido:
        if not adquirido:
            return False

        ahora = datetime.now()
        hora_actual = ahora.strftime("%H:%M")

        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM config_respaldos WHERE id = 1")
                cfg = cursor.fetchone()
                if not cfg or not cfg["activo"] or cfg["hora_programada"] != hora_actual:
                    return False
                if (
                    cfg["ultimo_respaldo"]
                    and cfg["ultimo_respaldo"].strftime("%Y-%m-%d %H:%M") == ahora.strftime("%Y-%m-%d %H:%M")
                ):
                    return False

                freq = cfg["frecuencia"]
                f_prog = cfg["fecha_programada"]
                ultimo_dia_mes = calendar.monthrange(ahora.year, ahora.month)[1]
                dia_mensual_objetivo = min(f_prog.day, ultimo_dia_mes) if f_prog else None
                debe_ejecutar = (
                    freq == "DIARIO"
                    or (freq == "FECHA_UNICA" and f_prog == ahora.date())
                    or (freq == "SEMANAL" and f_prog and f_prog.weekday() == ahora.weekday())
                    or (freq == "MENSUAL" and dia_mensual_objetivo is not None and dia_mensual_objetivo == ahora.day)
                )
                if not debe_ejecutar:
                    return False

                os.makedirs(BACKUP_DIR, exist_ok=True)
                nombre_archivo = f"respaldo_auto_{ahora.strftime('%Y%m%d_%H%M%S')}.sql"
                ruta_final = os.path.join(BACKUP_DIR, nombre_archivo)
                ruta_tmp = f"{ruta_final}.tmp"
                try:
                    with open(ruta_tmp, "w", encoding="utf-8") as f:
                        for chunk in generar_sql_respaldo_chunks():
                            f.write(chunk)
                    os.replace(ruta_tmp, ruta_final)
                except Exception:
                    if os.path.exists(ruta_tmp):
                        try:
                            os.remove(ruta_tmp)
                        except OSError:
                            pass
                    raise

                nuevo_activo = 0 if freq == "FECHA_UNICA" else 1
                cursor.execute(
                    "UPDATE config_respaldos SET ultimo_respaldo = NOW(), activo = %s WHERE id = 1",
                    (nuevo_activo,),
                )
                cursor.execute(
                    """INSERT INTO auditoria_logs (usuario, rol, accion, detalle, ip_origen, equipo)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (
                        "Sistema Automático",
                        "SUPERADMIN",
                        "RESPALDO_AUTO",
                        f"Generó respaldo programado: {nombre_archivo}",
                        "localhost",
                        "Servidor",
                    ),
                )
            conn.commit()
            logger.info("Respaldo automático generado: %s", nombre_archivo)
            return True


async def tarea_respaldos_programados() -> None:
    while True:
        await asyncio.sleep(20)
        try:
            await asyncio.to_thread(ejecutar_respaldo_programado_sync)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error ejecutando respaldo automático programado")

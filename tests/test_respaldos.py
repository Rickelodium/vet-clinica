"""Pruebas de parser SQL, validación de respaldos y recuperación preventiva automática."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from app.services import respaldos


def test_iterar_sentencias_sql_respeta_comillas_y_comentarios():
    sql = """
    -- Comentario con ; punto y coma
    # Otro comentario ;
    CREATE TABLE `usuarios` (id INT);
    /* Bloque comentado ; */
    INSERT INTO `usuarios` VALUES (1, 'Dr. O''Brien; Veterinario');
    """
    stmts = list(respaldos.iterar_sentencias_sql(sql))
    assert len(stmts) == 2
    assert "CREATE TABLE `usuarios`" in stmts[0]
    assert "O''Brien; Veterinario" in stmts[1]


def test_validar_respaldo_bloquea_comandos_peligrosos():
    sql_outfile = "CREATE TABLE usuarios (id INT); SELECT * INTO OUTFILE '/tmp/x' FROM usuarios;"
    with pytest.raises(ValueError, match="restringidos"):
        respaldos.validar_y_parsear_respaldo_sql(sql_outfile)

    sql_use = "USE otra_bd; CREATE TABLE usuarios (id INT);"
    with pytest.raises(ValueError, match="USE"):
        respaldos.validar_y_parsear_respaldo_sql(sql_use)

    sql_no_vetslan = "CREATE TABLE facturas_ajenas (id INT);"
    with pytest.raises(ValueError, match="no parece ser un respaldo válido"):
        respaldos.validar_y_parsear_respaldo_sql(sql_no_vetslan)


def test_validar_respaldo_acepta_texto_con_palabras_dentro_de_cadenas():
    sql = """
    CREATE TABLE `usuarios` (id INT, nota VARCHAR(100));
    INSERT INTO `usuarios` VALUES (1, 'Nota: no usar DROP DATABASE ni GRANT aquí');
    """
    stmts = respaldos.validar_y_parsear_respaldo_sql(sql)
    assert len(stmts) == 2


def test_restaurar_dispara_recuperacion_automatica_si_falla_a_medias(monkeypatch):
    @contextmanager
    def fake_lock(nombre, timeout_segundos=0):
        yield True

    recuperaciones = []

    monkeypatch.setattr(respaldos, "bloqueo_distribuido", fake_lock)
    monkeypatch.setattr(respaldos, "guardar_respaldo_preventivo_sync", lambda: "respaldo_pre_test.sql")

    def fallar_lote(stmts):
        raise RuntimeError("Error en sentencia SQL #2: tabla corrupta")

    def fake_recuperar(nombre_previo):
        recuperaciones.append(nombre_previo)
        return True

    monkeypatch.setattr(respaldos, "_ejecutar_lote_sentencias", fallar_lote)
    monkeypatch.setattr(respaldos, "_intentar_recuperar_desde_preventivo", fake_recuperar)
    monkeypatch.setattr(respaldos._db_pool, "cerrar_todas", lambda: None)

    sql_valido = "CREATE TABLE `usuarios` (id INT); INSERT INTO `usuarios` VALUES (1);"
    with pytest.raises(RuntimeError, match="Se revirtió automáticamente"):
        respaldos.restaurar_base_datos_sync(sql_valido)

    assert recuperaciones == ["respaldo_pre_test.sql"]

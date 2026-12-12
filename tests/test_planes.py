"""Pruebas de reglas de negocio: planes, tarifas dinámicas, Decimal y normalización de C.I."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.services.planes import (
    calcular_cobro_plan,
    calcular_estado_plan,
    calcular_precio_con_descuento_socio,
    construir_catalogo_planes,
    formatear_uyu_decimal,
    formatear_uyu_entero,
    normalizar_cedula,
    normalizar_tarifas,
    obtener_descuento_por_rubro,
    parsear_monto_decimal,
    parsear_peso_kg,
)


def test_normalizar_cedula_variantes():
    assert normalizar_cedula("4.123.456-7") == "41234567"
    assert normalizar_cedula("41234567") == "41234567"
    assert normalizar_cedula(" 4 123 456 / 7 ") == "41234567"
    assert normalizar_cedula("ab-123.45") == "AB12345"
    assert normalizar_cedula("") == ""


def test_decimal_precision_y_redondeo_half_up():
    calc = calcular_precio_con_descuento_socio("100.05", descuento_pct_override=10)
    assert isinstance(calc["precio_lista"], Decimal)
    assert isinstance(calc["descuento_monto"], Decimal)
    assert isinstance(calc["monto_final"], Decimal)
    # 100.05 * 10% = 10.005 -> ROUND_HALF_UP = 10.01
    assert calc["descuento_monto"] == Decimal("10.01")
    assert calc["monto_final"] == Decimal("90.04")

    calc2 = calcular_precio_con_descuento_socio(Decimal("333.33"), descuento_pct_override=15)
    # 333.33 * 15% = 49.9995 -> 50.00
    assert calc2["descuento_monto"] == Decimal("50.00")
    assert calc2["monto_final"] == Decimal("283.33")


def test_parsear_monto_decimal_valido_e_invalido():
    assert parsear_monto_decimal("1450,5") == Decimal("1450.50")
    assert parsear_monto_decimal("0") == Decimal("0.00")
    with pytest.raises(HTTPException):
        parsear_monto_decimal("-10")
    with pytest.raises(HTTPException):
        parsear_monto_decimal("NaN")
    with pytest.raises(HTTPException):
        parsear_monto_decimal("abc")


def test_formateo_uyu():
    assert formatear_uyu_entero(Decimal("4320.00")) == "4.320"
    assert formatear_uyu_decimal(Decimal("1440.50")) == "1.440,50"


def test_estados_socio_mensual_ciclo_completo():
    # Al día (dentro de 30d) + en carencia (alta hoy)
    plan_ok = calcular_estado_plan(
        "SOCIO",
        date(2026, 5, 1),
        hoy=date(2026, 5, 10),
        fecha_alta_socio=date(2026, 5, 1),
        sin_carencia=False,
    )
    assert plan_ok["estado"] == "AL_DIA"
    assert plan_ok["en_carencia"] is True
    assert plan_ok["dias_carencia_restantes"] == 21
    assert plan_ok["tiene_descuento_tienda"] is True
    assert plan_ok["descuento_tienda_pct"] == 10
    assert plan_ok["tiene_descuento_cirugia"] is False

    # En tolerancia hasta el 15 del mes siguiente (pago 10/12 -> tolerancia hasta 15/01)
    plan_tol = calcular_estado_plan(
        "SOCIO",
        date(2026, 12, 10),
        hoy=date(2027, 1, 14),
        fecha_alta_socio=date(2026, 1, 1),
        sin_carencia=True,
    )
    assert plan_tol["estado"] == "TOLERANCIA"
    assert plan_tol["fin_tolerancia"] == date(2027, 1, 15)
    assert plan_tol["tiene_descuento_tienda"] is True

    # Moroso (pasó día 15, menos de 60 días)
    plan_mora = calcular_estado_plan("SOCIO", date(2026, 12, 10), hoy=date(2027, 1, 20), sin_carencia=True)
    assert plan_mora["estado"] == "MOROSO"
    assert plan_mora["tiene_descuento_tienda"] is False
    assert plan_mora["saldo_pendiente"] == Decimal("450.00")

    # Baja automática (>= 60 días)
    plan_baja = calcular_estado_plan("SOCIO", date(2026, 1, 1), hoy=date(2026, 4, 15), sin_carencia=True)
    assert plan_baja["estado"] == "BAJA"
    assert plan_baja["tiene_descuento_tienda"] is False
    assert plan_baja["cuotas_adeudadas"] >= 2
    assert plan_baja["monto_reactivar"] == plan_baja["monto_deuda"] + Decimal("450.00")


def test_socio_anual_contado_beneficios_exclusivos():
    plan = calcular_estado_plan("SOCIO_ANUAL_CONTADO", date(2026, 1, 1), hoy=date(2026, 6, 1))
    assert plan["estado"] == "AL_DIA"
    assert plan["en_carencia"] is False
    assert plan["tarifa"] == Decimal("4320.00")
    assert plan["tiene_descuento_tienda"] is True
    assert plan["tiene_descuento_cirugia"] is True
    assert plan["prioridad_urgencia"] is True

    assert obtener_descuento_por_rubro(plan, "Cirugía")[0] == 15
    assert obtener_descuento_por_rubro(plan, "Urgencia")[0] == 50
    assert obtener_descuento_por_rubro(plan, "Pastillas")[0] == 10


def test_tarifas_personalizadas_desde_bd():
    tarifas_custom = normalizar_tarifas(
        {
            "precio_pago_unico": Decimal("2000.00"),
            "precio_matricula": Decimal("1800.00"),
            "precio_socio_mensual": Decimal("600.00"),
            "descuento_socio_anual_pct": 25,
            "descuento_socio_tienda_pct": 12,
            "descuento_anual_cirugia_pct": 20,
            "descuento_anual_urgencia_pct": 40,
        }
    )
    # 600 * 0.75 = 450/mes -> 5400/año (ahorro 1800)
    assert tarifas_custom["precio_socio_anual_mensual"] == Decimal("450.00")
    assert tarifas_custom["precio_socio_anual_contado"] == Decimal("5400.00")
    assert tarifas_custom["ahorro_socio_anual_contado"] == Decimal("1800.00")

    catalogo = construir_catalogo_planes(tarifas_custom)
    assert catalogo["PAGO_UNICO"]["precio_final"] == Decimal("2000.00")
    assert catalogo["SOCIO_ANUAL_CONTADO"]["precio_final"] == Decimal("5400.00")

    cobro = calcular_cobro_plan(None, "SOCIO", es_alta=True, incluir_matricula=True, tarifas=tarifas_custom)
    assert cobro["monto_total"] == Decimal("2400.00")


def test_parsear_peso_kg():
    assert parsear_peso_kg("12,5") == Decimal("12.50")
    assert parsear_peso_kg("") is None
    with pytest.raises(HTTPException):
        parsear_peso_kg("0")
    with pytest.raises(HTTPException):
        parsear_peso_kg("1500")

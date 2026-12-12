"""Lógica de negocio de planes, tarifas dinámicas, descuentos con Decimal y normalización de C.I."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping, Optional

from fastapi import HTTPException

from app.config import (
    NOMBRES_PLAN,
    TARIFAS_POR_DEFECTO,
    TIPOS_PLAN_VALIDOS,
    TIPOS_SOCIO,
)

DOS_DECIMALES = Decimal("0.01")
CERO = Decimal("0.00")
CIEN = Decimal("100")


def to_decimal(valor: Any) -> Decimal:
    """Convierte un valor numérico/cadena a Decimal exacto con 2 decimales (ROUND_HALF_UP)."""
    if isinstance(valor, Decimal):
        return valor.quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    if isinstance(valor, int):
        return Decimal(valor).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    try:
        return Decimal(str(valor).strip().replace(",", ".")).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Monto decimal inválido: {valor!r}") from exc


def parsear_monto_decimal(
    raw: Any,
    minimo: Decimal = CERO,
    maximo: Decimal = Decimal("99999999.99"),
    nombre_campo: str = "Monto",
) -> Decimal:
    """Valida y parsea un monto monetario ingresado por formulario sin usar float."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise HTTPException(status_code=400, detail=f"{nombre_campo} requerido.")
    texto = str(raw).strip().replace(",", ".")
    try:
        val = Decimal(texto)
    except InvalidOperation:
        raise HTTPException(status_code=400, detail=f"{nombre_campo} inválido.")
    if not val.is_finite():
        raise HTTPException(status_code=400, detail=f"{nombre_campo} inválido.")
    val = val.quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    if val < minimo or val > maximo:
        raise HTTPException(
            status_code=400,
            detail=f"{nombre_campo} fuera de rango permitido ({minimo} a {maximo}).",
        )
    return val


def normalizar_cedula(cedula: str) -> str:
    """Normaliza una C.I. eliminando puntos, guiones y espacios.

    Ej.: '4.123.456-7' -> '41234567'; ' 3 456 789 1 ' -> '34567891'.
    Si el documento contiene letras (pasaporte/extranjero), conserva alfanuméricos en mayúscula.
    """
    if not cedula:
        return ""
    limpia = re.sub(r"[^0-9A-Za-z]+", "", cedula.strip()).upper()
    return limpia[:20]


def formatear_uyu_entero(valor: Any) -> str:
    """Formatea un monto entero estilo es-UY (ej.: 4320 -> '4.320')."""
    d = to_decimal(valor)
    entero = int(d.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return f"{entero:,}".replace(",", ".")


def formatear_uyu_decimal(valor: Any) -> str:
    """Formatea un monto con 2 decimales estilo es-UY (ej.: 1440.50 -> '1.440,50')."""
    d = to_decimal(valor)
    signo = "-" if d < 0 else ""
    d_abs = abs(d)
    entero_str, dec_str = f"{d_abs:.2f}".split(".")
    entero_fmt = f"{int(entero_str):,}".replace(",", ".")
    return f"{signo}{entero_fmt},{dec_str}"


def normalizar_tarifas(tarifas: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Combina tarifas provistas con valores por defecto y calcula derivados exactos con Decimal."""
    base: dict[str, Any] = dict(TARIFAS_POR_DEFECTO)
    if tarifas:
        for k in base:
            if k in tarifas and tarifas[k] is not None:
                base[k] = tarifas[k]

    precio_pago_unico = to_decimal(base["precio_pago_unico"])
    precio_matricula = to_decimal(base["precio_matricula"])
    precio_socio_mensual = to_decimal(base["precio_socio_mensual"])

    desc_anual_pct = max(0, min(100, int(base["descuento_socio_anual_pct"])))
    desc_tienda_pct = max(0, min(100, int(base["descuento_socio_tienda_pct"])))
    desc_cirugia_pct = max(0, min(100, int(base["descuento_anual_cirugia_pct"])))
    desc_urgencia_pct = max(0, min(100, int(base["descuento_anual_urgencia_pct"])))

    factor_anual = (CIEN - Decimal(desc_anual_pct)) / CIEN
    precio_anual_mensual = (precio_socio_mensual * factor_anual).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    ahorro_anual_mensual = (precio_socio_mensual - precio_anual_mensual).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    precio_anual_sin_desc = (precio_socio_mensual * Decimal("12")).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    precio_anual_contado = (precio_anual_mensual * Decimal("12")).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    ahorro_anual_contado = (precio_anual_sin_desc - precio_anual_contado).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)

    return {
        "precio_pago_unico": precio_pago_unico,
        "precio_matricula": precio_matricula,
        "precio_socio_mensual": precio_socio_mensual,
        "descuento_socio_anual_pct": desc_anual_pct,
        "precio_socio_anual_mensual": precio_anual_mensual,
        "ahorro_socio_anual_mensual": ahorro_anual_mensual,
        "precio_socio_anual_sin_desc": precio_anual_sin_desc,
        "precio_socio_anual_contado": precio_anual_contado,
        "ahorro_socio_anual_contado": ahorro_anual_contado,
        "descuento_socio_tienda_pct": desc_tienda_pct,
        "descuento_anual_cirugia_pct": desc_cirugia_pct,
        "descuento_anual_urgencia_pct": desc_urgencia_pct,
        "dias_cobertura_mensual": max(1, int(base["dias_cobertura_mensual"])),
        "dias_cobertura_anual": max(30, int(base["dias_cobertura_anual"])),
        "dias_tolerancia_anual": max(0, int(base["dias_tolerancia_anual"])),
        "dias_baja_impago": max(31, int(base["dias_baja_impago"])),
        "dias_carencia_socio": max(0, int(base["dias_carencia_socio"])),
        "permanencia_minima_meses": max(0, int(base["permanencia_minima_meses"])),
        "dia_tolerancia_mes_siguiente": max(1, min(28, int(base["dia_tolerancia_mes_siguiente"]))),
        "actualizado_en": tarifas.get("actualizado_en") if tarifas else None,
        "actualizado_por": tarifas.get("actualizado_por") if tarifas else None,
    }


def _dia_tolerancia_mes_siguiente(fecha_base: date, dia_tolerancia: int) -> date:
    if fecha_base.month == 12:
        return date(fecha_base.year + 1, 1, dia_tolerancia)
    return date(fecha_base.year, fecha_base.month + 1, dia_tolerancia)


def construir_catalogo_planes(tarifas: Optional[Mapping[str, Any]] = None) -> dict[str, dict[str, Any]]:
    t = normalizar_tarifas(tarifas)
    mat_txt = formatear_uyu_entero(t["precio_matricula"])
    ahorro_txt = formatear_uyu_entero(t["ahorro_socio_anual_contado"])
    desc_anual = t["descuento_socio_anual_pct"]
    desc_tienda = t["descuento_socio_tienda_pct"]
    desc_cir = t["descuento_anual_cirugia_pct"]
    desc_urg = t["descuento_anual_urgencia_pct"]
    dia_tol = t["dia_tolerancia_mes_siguiente"]

    return {
        "PAGO_UNICO": {
            "codigo": "PAGO_UNICO",
            "nombre": NOMBRES_PLAN["PAGO_UNICO"],
            "precio_lista": t["precio_pago_unico"],
            "descuento_pct": 0,
            "descuento_monto": CERO,
            "precio_final": t["precio_pago_unico"],
            "cobertura": "Consulta particular aislada (sin afiliación ni compromiso)",
            "beneficio_tienda": "Atención inmediata sin descuento de socio (0%)",
        },
        "SOCIO": {
            "codigo": "SOCIO",
            "nombre": NOMBRES_PLAN["SOCIO"],
            "precio_lista": t["precio_socio_mensual"],
            "descuento_pct": 0,
            "descuento_monto": CERO,
            "precio_final": t["precio_socio_mensual"],
            "cobertura": (
                f"{t['dias_cobertura_mensual']} días + tolerancia hasta el {dia_tol} del mes siguiente · "
                f"Permanencia mín. {t['permanencia_minima_meses']} meses · Carencia {t['dias_carencia_socio']}d en consultas "
                f"(salvo matrícula ${mat_txt})"
            ),
            "beneficio_tienda": (
                f"{desc_tienda}% OFF en medicación, alimento y juguetes "
                "(sin bonif. en cirugías ni prioridad/bonif. en urgencias)"
            ),
        },
        "SOCIO_ANUAL_CONTADO": {
            "codigo": "SOCIO_ANUAL_CONTADO",
            "nombre": f"Socio Anual Premium (Contado {desc_anual}% OFF)",
            "precio_lista": t["precio_socio_anual_sin_desc"],
            "descuento_pct": desc_anual,
            "descuento_monto": t["ahorro_socio_anual_contado"],
            "precio_final": t["precio_socio_anual_contado"],
            "cobertura": (
                f"12 meses ({t['dias_cobertura_anual']} días) + {t['dias_tolerancia_anual']}d de tolerancia · "
                "SIN carencia (consulta cubierta desde el día 1)"
            ),
            "beneficio_tienda": (
                f"{desc_anual}% OFF anual (-${ahorro_txt}) + {desc_tienda}% OFF tienda/medicación + "
                f"{desc_cir}% OFF cirugías + Prioridad y {desc_urg}% OFF en urgencias"
            ),
        },
        "SOCIO_ANUAL_MENSUAL": {
            "codigo": "SOCIO_ANUAL_MENSUAL",
            "nombre": NOMBRES_PLAN["SOCIO_ANUAL_MENSUAL"],
            "precio_lista": t["precio_socio_mensual"],
            "descuento_pct": desc_anual,
            "descuento_monto": t["ahorro_socio_anual_mensual"],
            "precio_final": t["precio_socio_anual_mensual"],
            "cobertura": f"{t['dias_cobertura_mensual']} días + tolerancia hasta el {dia_tol} del mes siguiente",
            "beneficio_tienda": f"{desc_tienda}% OFF en medicación, alimento y juguetes",
        },
    }


def calcular_estado_plan(
    tipo_cliente: str,
    fecha_ultimo_pago: date,
    hoy: Optional[date] = None,
    fecha_alta_socio: Optional[date] = None,
    sin_carencia: bool = False,
    tarifas: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Calcula estado del plan, carencia, tolerancia, baja automática, deuda y descuentos usando Decimal."""
    t = normalizar_tarifas(tarifas)
    hoy = hoy or date.today()
    if isinstance(fecha_ultimo_pago, datetime):
        fecha_ultimo_pago = fecha_ultimo_pago.date()
    if isinstance(fecha_alta_socio, datetime):
        fecha_alta_socio = fecha_alta_socio.date()

    tipo = tipo_cliente if tipo_cliente in TIPOS_PLAN_VALIDOS else "PAGO_UNICO"
    catalogo = construir_catalogo_planes(t)
    info_plan = catalogo[tipo]
    dias_desde_pago = (hoy - fecha_ultimo_pago).days

    if tipo == "PAGO_UNICO":
        precio_unico = t["precio_pago_unico"]
        return {
            "tipo_cliente": tipo,
            "plan_nombre": info_plan["nombre"],
            "es_socio": False,
            "es_anual": False,
            "estado": "PARTICULAR",
            "tarifa": precio_unico,
            "cuota_mensual": precio_unico,
            "fecha_ultimo_pago": fecha_ultimo_pago,
            "fin_cobertura": None,
            "fin_tolerancia": None,
            "fecha_baja": None,
            "dias_desde_pago": dias_desde_pago,
            "dias_restantes": 0,
            "dias_tolerancia_restantes": 0,
            "dias_para_baja": None,
            "en_carencia": False,
            "dias_carencia_restantes": 0,
            "fecha_fin_carencia": None,
            "sin_carencia": True,
            "es_reciente_30d": 0 <= dias_desde_pago <= 30,
            "tiene_descuento_tienda": False,
            "descuento_tienda_pct": 0,
            "tiene_descuento_cirugia": False,
            "descuento_cirugia_pct": 0,
            "tiene_beneficio_urgencia": False,
            "descuento_urgencia_pct": 0,
            "prioridad_urgencia": False,
            "cuotas_adeudadas": 0,
            "monto_deuda": CERO,
            "monto_mes_curso": precio_unico,
            "monto_reactivar": precio_unico,
            "saldo_pendiente": CERO,
            "necesita_aviso": False,
            "orden_aviso": 9,
        }

    dias_mensual = t["dias_cobertura_mensual"]
    dias_baja = t["dias_baja_impago"]

    if tipo == "SOCIO_ANUAL_CONTADO":
        precio_anual = t["precio_socio_anual_contado"]
        cuota_ref = t["precio_socio_anual_mensual"]
        fin_cobertura = fecha_ultimo_pago + timedelta(days=t["dias_cobertura_anual"])
        fin_tolerancia = fin_cobertura + timedelta(days=t["dias_tolerancia_anual"])
        fecha_baja = fin_cobertura + timedelta(days=dias_baja)
        dias_restantes = (fin_cobertura - hoy).days
        dias_tolerancia_restantes = (fin_tolerancia - hoy).days
        dias_para_baja = max(0, (fecha_baja - hoy).days)

        if hoy <= fin_cobertura:
            estado = "AL_DIA"
            tiene_desc = True
            cuotas_adeudadas = 0
            monto_deuda = CERO
            saldo_pendiente = CERO
            necesita_aviso = dias_restantes <= 15
            orden_aviso = 4
        elif hoy <= fin_tolerancia:
            estado = "TOLERANCIA"
            tiene_desc = True
            cuotas_adeudadas = 0
            monto_deuda = CERO
            saldo_pendiente = CERO
            necesita_aviso = True
            orden_aviso = 3
        elif hoy < fecha_baja:
            estado = "MOROSO"
            tiene_desc = False
            cuotas_adeudadas = 1
            monto_deuda = cuota_ref
            saldo_pendiente = precio_anual
            necesita_aviso = True
            orden_aviso = 2
        else:
            estado = "BAJA"
            tiene_desc = False
            dias_vencido = max(dias_baja, (hoy - fin_cobertura).days)
            cuotas_adeudadas = max(1, (dias_vencido // dias_mensual) - 1)
            monto_deuda = (cuota_ref * Decimal(cuotas_adeudadas)).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
            saldo_pendiente = (monto_deuda + precio_anual).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
            necesita_aviso = True
            orden_aviso = 1

        return {
            "tipo_cliente": tipo,
            "plan_nombre": info_plan["nombre"],
            "es_socio": True,
            "es_anual": True,
            "estado": estado,
            "tarifa": precio_anual,
            "cuota_mensual": cuota_ref,
            "fecha_ultimo_pago": fecha_ultimo_pago,
            "fin_cobertura": fin_cobertura,
            "fin_tolerancia": fin_tolerancia,
            "fecha_baja": fecha_baja,
            "dias_desde_pago": dias_desde_pago,
            "dias_restantes": dias_restantes,
            "dias_tolerancia_restantes": max(0, dias_tolerancia_restantes),
            "dias_para_baja": dias_para_baja,
            "en_carencia": False,
            "dias_carencia_restantes": 0,
            "fecha_fin_carencia": None,
            "sin_carencia": True,
            "es_reciente_30d": False,
            "tiene_descuento_tienda": tiene_desc,
            "descuento_tienda_pct": t["descuento_socio_tienda_pct"] if tiene_desc else 0,
            "tiene_descuento_cirugia": tiene_desc,
            "descuento_cirugia_pct": t["descuento_anual_cirugia_pct"] if tiene_desc else 0,
            "tiene_beneficio_urgencia": tiene_desc,
            "descuento_urgencia_pct": t["descuento_anual_urgencia_pct"] if tiene_desc else 0,
            "prioridad_urgencia": tiene_desc,
            "cuotas_adeudadas": cuotas_adeudadas,
            "monto_deuda": monto_deuda,
            "monto_mes_curso": precio_anual,
            "monto_reactivar": (monto_deuda + precio_anual).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP),
            "saldo_pendiente": saldo_pendiente,
            "necesita_aviso": necesita_aviso,
            "orden_aviso": orden_aviso,
        }

    # Socio Mensual (o plan heredado SOCIO_ANUAL_MENSUAL)
    cuota = t["precio_socio_anual_mensual"] if tipo == "SOCIO_ANUAL_MENSUAL" else t["precio_socio_mensual"]
    fin_cobertura = fecha_ultimo_pago + timedelta(days=dias_mensual)
    fin_tolerancia = max(
        fin_cobertura,
        _dia_tolerancia_mes_siguiente(fecha_ultimo_pago, t["dia_tolerancia_mes_siguiente"]),
    )
    fecha_baja = fecha_ultimo_pago + timedelta(days=dias_baja)
    dias_restantes = (fin_cobertura - hoy).days
    dias_tolerancia_restantes = (fin_tolerancia - hoy).days
    dias_para_baja = max(0, (fecha_baja - hoy).days)

    if hoy <= fin_cobertura:
        estado = "AL_DIA"
        tiene_desc = True
        cuotas_adeudadas = 0
        monto_deuda = CERO
        saldo_pendiente = CERO
        necesita_aviso = dias_restantes <= 5
        orden_aviso = 4
    elif hoy <= fin_tolerancia:
        estado = "TOLERANCIA"
        tiene_desc = True
        cuotas_adeudadas = 0
        monto_deuda = CERO
        saldo_pendiente = CERO
        necesita_aviso = True
        orden_aviso = 3
    elif dias_desde_pago < dias_baja:
        estado = "MOROSO"
        tiene_desc = False
        cuotas_adeudadas = 1
        monto_deuda = cuota
        saldo_pendiente = cuota
        necesita_aviso = True
        orden_aviso = 2
    else:
        estado = "BAJA"
        tiene_desc = False
        meses_sin_pago = max(2, dias_desde_pago // dias_mensual)
        cuotas_adeudadas = max(1, meses_sin_pago - 1)
        monto_deuda = (cuota * Decimal(cuotas_adeudadas)).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
        saldo_pendiente = (monto_deuda + cuota).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
        necesita_aviso = True
        orden_aviso = 1

    en_carencia = False
    dias_carencia_restantes = 0
    fecha_fin_carencia = None
    dias_carencia = t["dias_carencia_socio"]
    if dias_carencia > 0 and not bool(sin_carencia) and fecha_alta_socio is not None and estado in ("AL_DIA", "TOLERANCIA"):
        fecha_fin_carencia = fecha_alta_socio + timedelta(days=dias_carencia)
        if hoy < fecha_fin_carencia:
            en_carencia = True
            dias_carencia_restantes = (fecha_fin_carencia - hoy).days

    return {
        "tipo_cliente": tipo,
        "plan_nombre": info_plan["nombre"],
        "es_socio": True,
        "es_anual": False,
        "estado": estado,
        "tarifa": cuota,
        "cuota_mensual": cuota,
        "fecha_ultimo_pago": fecha_ultimo_pago,
        "fin_cobertura": fin_cobertura,
        "fin_tolerancia": fin_tolerancia,
        "fecha_baja": fecha_baja,
        "dias_desde_pago": dias_desde_pago,
        "dias_restantes": dias_restantes,
        "dias_tolerancia_restantes": max(0, dias_tolerancia_restantes),
        "dias_para_baja": dias_para_baja,
        "en_carencia": en_carencia,
        "dias_carencia_restantes": dias_carencia_restantes,
        "fecha_fin_carencia": fecha_fin_carencia,
        "sin_carencia": bool(sin_carencia) or not en_carencia,
        "es_reciente_30d": False,
        "tiene_descuento_tienda": tiene_desc,
        "descuento_tienda_pct": t["descuento_socio_tienda_pct"] if tiene_desc else 0,
        "tiene_descuento_cirugia": False,
        "descuento_cirugia_pct": 0,
        "tiene_beneficio_urgencia": False,
        "descuento_urgencia_pct": 0,
        "prioridad_urgencia": False,
        "cuotas_adeudadas": cuotas_adeudadas,
        "monto_deuda": monto_deuda,
        "monto_mes_curso": cuota,
        "monto_reactivar": (monto_deuda + cuota).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP),
        "saldo_pendiente": saldo_pendiente,
        "necesita_aviso": necesita_aviso,
        "orden_aviso": orden_aviso,
    }


def calcular_cobro_plan(
    plan_actual: Optional[dict[str, Any]],
    nuevo_tipo: str,
    es_alta: bool = False,
    incluir_matricula: bool = False,
    tarifas: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Calcula monto del plan, bonificación anual, matrícula opcional y deuda si estaba en baja."""
    t = normalizar_tarifas(tarifas)
    tipo = nuevo_tipo if nuevo_tipo in TIPOS_PLAN_VALIDOS else "PAGO_UNICO"
    info_nuevo = construir_catalogo_planes(t)[tipo]

    cuotas_deuda = 0
    monto_deuda = CERO
    if es_alta:
        tipo_movimiento = "ALTA"
    elif plan_actual and plan_actual["estado"] == "BAJA" and tipo in TIPOS_SOCIO:
        tipo_movimiento = "REACTIVACION"
        cuotas_deuda = int(plan_actual["cuotas_adeudadas"])
        monto_deuda = to_decimal(plan_actual["monto_deuda"])
    else:
        tipo_movimiento = "RENOVACION"

    monto_plan = to_decimal(info_nuevo["precio_final"])
    descuento_pct = int(info_nuevo["descuento_pct"])
    descuento_monto = to_decimal(info_nuevo["descuento_monto"])
    aplica_matricula = bool(incluir_matricula) and tipo == "SOCIO" and (
        es_alta or not plan_actual or not plan_actual["es_socio"] or plan_actual.get("en_carencia", False)
    )
    monto_matricula = t["precio_matricula"] if aplica_matricula else CERO
    monto_total = (monto_deuda + monto_plan + monto_matricula).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)

    return {
        "tipo_movimiento": tipo_movimiento,
        "tipo_cliente": tipo,
        "plan_nombre": info_nuevo["nombre"],
        "cuotas_deuda": cuotas_deuda,
        "monto_deuda": monto_deuda,
        "monto_plan": monto_plan,
        "monto_matricula": monto_matricula,
        "descuento_pct": descuento_pct,
        "descuento_monto": descuento_monto,
        "monto_total": monto_total,
    }


def obtener_descuento_por_rubro(
    plan: Mapping[str, Any],
    tipo_item: str,
    tarifas: Optional[Mapping[str, Any]] = None,
) -> tuple[int, str]:
    """Devuelve (porcentaje, etiqueta) según el rubro y el plan vigente del propietario."""
    t = normalizar_tarifas(tarifas)
    if tipo_item == "Cirugía":
        if plan.get("tiene_descuento_cirugia"):
            pct = int(plan.get("descuento_cirugia_pct") or t["descuento_anual_cirugia_pct"])
            return pct, f"Bonif. Socio Anual — Cirugía {pct}%"
        return 0, "Sin bonificación en cirugías (exclusivo Socio Anual Contado)"
    if tipo_item == "Urgencia":
        if plan.get("tiene_beneficio_urgencia"):
            pct = int(plan.get("descuento_urgencia_pct") or t["descuento_anual_urgencia_pct"])
            return pct, f"Bonif. Socio Anual — Urgencia {pct}%"
        return 0, "Sin bonificación en urgencias (exclusivo Socio Anual Contado)"
    if plan.get("tiene_descuento_tienda"):
        pct = int(plan.get("descuento_tienda_pct") or t["descuento_socio_tienda_pct"])
        return pct, f"Desc. Socio {pct}%"
    return 0, "Sin descuento de socio (0%)"


def calcular_precio_con_descuento_socio(
    precio_lista: Decimal | str | int | float,
    tiene_descuento_socio: bool = False,
    descuento_pct_override: Optional[int] = None,
    tarifas: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Calcula descuento y monto final usando Decimal con ROUND_HALF_UP."""
    t = normalizar_tarifas(tarifas)
    lista_d = to_decimal(precio_lista)
    if descuento_pct_override is not None:
        pct = max(0, min(100, int(descuento_pct_override)))
    else:
        pct = t["descuento_socio_tienda_pct"] if tiene_descuento_socio else 0
    desc_monto = (lista_d * Decimal(pct) / CIEN).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    total = (lista_d - desc_monto).quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)
    return {
        "precio_lista": lista_d,
        "descuento_pct": pct,
        "descuento_monto": desc_monto,
        "monto_final": total,
    }


def parsear_peso_kg(peso_kg: Optional[str]) -> Optional[Decimal]:
    if not peso_kg or not peso_kg.strip():
        return None
    normalizado = peso_kg.strip().replace(",", ".")
    try:
        valor_float = float(normalizado)
        valor = Decimal(normalizado)
    except (ValueError, InvalidOperation):
        raise HTTPException(status_code=400, detail="Peso inválido. Ingresa un número válido (ej: 12.5).")
    if not math.isfinite(valor_float) or not valor.is_finite() or valor <= 0 or valor >= 1000:
        raise HTTPException(status_code=400, detail="El peso debe ser mayor a 0 y menor a 1000 kg.")
    return valor.quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)

"""Rutas de caja, renovaciones de planes, cobros, mostrador, correcciones y devoluciones."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.config import CATEGORIAS_MOSTRADOR, TIPOS_PLAN_OFERTADOS
from app.db import obtener_conexion
from app.security import exigir_sesion_accion, registrar_auditoria, set_flash, verificar_csrf
from app.services.boveda import cifrar_campo, descifrar_fila
from app.services.planes import (
    CERO,
    calcular_cobro_plan,
    calcular_estado_plan,
    calcular_precio_con_descuento_socio,
    formatear_uyu_decimal,
    formatear_uyu_entero,
    obtener_descuento_por_rubro,
    parsear_monto_decimal,
)
from app.services.tarifas import invalidar_cache_resumen, obtener_tarifas

router = APIRouter()


@router.post("/propietario/{propietario_id}/renovar")
def renovar_pago(
    request: Request,
    propietario_id: int,
    paciente_id: int = Form(...),
    tipo_cliente: str = Form("PAGO_UNICO"),
    incluir_matricula: int = Form(0),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    tarifas = obtener_tarifas()
    tipo_valido = tipo_cliente if tipo_cliente in TIPOS_PLAN_OFERTADOS else "PAGO_UNICO"

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT p.id, pr.tipo_cliente AS tipo_actual, pr.fecha_ultimo_pago,
                          pr.fecha_alta_socio, pr.sin_carencia
                   FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                   WHERE p.id = %s AND p.propietario_id = %s LIMIT 1""",
                (paciente_id, propietario_id),
            )
            fila = cursor.fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Relación paciente/propietario no encontrada.")

            plan_actual = calcular_estado_plan(
                fila["tipo_actual"],
                fila["fecha_ultimo_pago"],
                fecha_alta_socio=fila.get("fecha_alta_socio"),
                sin_carencia=bool(fila.get("sin_carencia")),
                tarifas=tarifas,
            )
            paga_matricula = bool(incluir_matricula == 1 and tipo_valido == "SOCIO")
            cobro = calcular_cobro_plan(
                plan_actual,
                tipo_valido,
                incluir_matricula=paga_matricula,
                tarifas=tarifas,
            )

            hoy_actual = date.today()
            if tipo_valido == "PAGO_UNICO":
                nueva_fecha_alta = None
                nuevo_sin_carencia = 0
            elif tipo_valido == "SOCIO_ANUAL_CONTADO":
                nueva_fecha_alta = fila.get("fecha_alta_socio") or hoy_actual
                nuevo_sin_carencia = 1
            else:
                if plan_actual["es_socio"]:
                    nueva_fecha_alta = fila.get("fecha_alta_socio") or fila["fecha_ultimo_pago"]
                    nuevo_sin_carencia = 1 if (fila.get("sin_carencia") or cobro["monto_matricula"] > 0) else 0
                else:
                    nueva_fecha_alta = hoy_actual
                    nuevo_sin_carencia = 1 if cobro["monto_matricula"] > 0 else 0

            cursor.execute(
                """UPDATE propietarios
                   SET fecha_ultimo_pago = CURDATE(), tipo_cliente = %s, fecha_alta_socio = %s, sin_carencia = %s
                   WHERE id = %s""",
                (tipo_valido, nueva_fecha_alta, nuevo_sin_carencia, propietario_id),
            )

            if cobro["tipo_movimiento"] == "REACTIVACION":
                detalle = (
                    f"Reactivó socio ({cobro['plan_nombre']}): deuda {cobro['cuotas_deuda']} cuota(s) "
                    f"(${formatear_uyu_entero(cobro['monto_deuda'])}) + mes/plan actual "
                    f"(${formatear_uyu_entero(cobro['monto_plan'])}) = Total ${formatear_uyu_entero(cobro['monto_total'])}"
                )
                accion_audit = "REACTIVAR_SOCIO"
                msg_flash = (
                    f"Socio reactivado con todos los derechos ({tarifas['descuento_socio_tienda_pct']}% OFF activo nuevamente). "
                    f"Cobro registrado: deuda ${formatear_uyu_entero(cobro['monto_deuda'])} + "
                    f"plan ${formatear_uyu_entero(cobro['monto_plan'])} = Total ${formatear_uyu_entero(cobro['monto_total'])}."
                )
            else:
                detalle = f"Registró {cobro['plan_nombre']} — Total ${formatear_uyu_entero(cobro['monto_total'])}"
                if cobro["monto_matricula"] > 0:
                    detalle += (
                        f" (incl. matrícula/consulta ${formatear_uyu_entero(cobro['monto_matricula'])}, sin carencia)"
                    )
                if cobro["descuento_pct"] > 0:
                    detalle += (
                        f" (Bonificación anual {cobro['descuento_pct']}%: -${formatear_uyu_entero(cobro['descuento_monto'])})"
                    )
                accion_audit = "RENOVAR_PLAN"
                msg_flash = f"Pago registrado ({cobro['plan_nombre']}): Total ${formatear_uyu_entero(cobro['monto_total'])}."
                if cobro["monto_matricula"] > 0:
                    msg_flash += (
                        f" Incluye matrícula (${formatear_uyu_entero(cobro['monto_matricula'])}): queda sin carencia."
                    )
                if cobro["descuento_pct"] > 0:
                    msg_flash += (
                        f" Bonificación anual aplicada: -{cobro['descuento_pct']}% "
                        f"(-${formatear_uyu_entero(cobro['descuento_monto'])})."
                    )

            cursor.execute(
                """INSERT INTO pagos_planes
                   (propietario_id, paciente_id, tipo_movimiento, tipo_cliente, cuotas_deuda, monto_deuda,
                    monto_plan, descuento_pct, descuento_monto, monto_total, cobrado_por, detalle)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    propietario_id,
                    paciente_id,
                    cobro["tipo_movimiento"],
                    tipo_valido,
                    cobro["cuotas_deuda"],
                    cobro["monto_deuda"],
                    cobro["monto_plan"] + cobro["monto_matricula"],
                    cobro["descuento_pct"],
                    cobro["descuento_monto"],
                    cobro["monto_total"],
                    user["nombre_completo"],
                    cifrar_campo(detalle[:255]),
                ),
            )
            registrar_auditoria(
                cursor,
                request,
                user,
                accion_audit,
                f"Propietario #{propietario_id} (paciente #{paciente_id}): {detalle}",
            )
        conn.commit()

    invalidar_cache_resumen()
    set_flash(request, "msg", msg_flash)
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/medicamento/{suministro_id}/cobrar")
def cobrar_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    precio_lista: str = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))
    precio_decimal = parsear_monto_decimal(precio_lista, minimo=CERO, nombre_campo="Precio de lista")
    tarifas = obtener_tarifas()

    msg_flash = ""
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT s.tipo, pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                   FROM suministros_medicamentos s
                   INNER JOIN pacientes p ON s.paciente_id = p.id
                   INNER JOIN propietarios pr ON p.propietario_id = pr.id
                   WHERE s.id = %s AND s.paciente_id = %s AND s.estado = 'PENDIENTE' LIMIT 1""",
                (suministro_id, paciente_id),
            )
            fila = cursor.fetchone()
            if not fila:
                raise HTTPException(status_code=404, detail="Suministro pendiente no encontrado.")

            plan = calcular_estado_plan(
                fila["tipo_cliente"],
                fila["fecha_ultimo_pago"],
                fecha_alta_socio=fila.get("fecha_alta_socio"),
                sin_carencia=bool(fila.get("sin_carencia")),
                tarifas=tarifas,
            )
            pct_desc, etiq_desc = obtener_descuento_por_rubro(plan, fila["tipo"], tarifas=tarifas)
            calc = calcular_precio_con_descuento_socio(
                precio_decimal,
                descuento_pct_override=pct_desc,
                tarifas=tarifas,
            )

            cursor.execute(
                """UPDATE suministros_medicamentos
                   SET estado = 'COBRADO', precio_lista = %s, descuento_pct = %s, descuento_monto = %s,
                       monto = %s, fecha_cobro = NOW(), cobrado_por = %s
                   WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'""",
                (
                    calc["precio_lista"],
                    calc["descuento_pct"],
                    calc["descuento_monto"],
                    calc["monto_final"],
                    user["nombre_completo"],
                    suministro_id,
                    paciente_id,
                ),
            )
            if cursor.rowcount > 0:
                if calc["descuento_pct"] > 0:
                    detalle_cobro = (
                        f"Cobró ${formatear_uyu_decimal(calc['monto_final'])} "
                        f"(Lista ${formatear_uyu_decimal(calc['precio_lista'])} - {etiq_desc}: "
                        f"-${formatear_uyu_decimal(calc['descuento_monto'])}) "
                        f"por [{fila['tipo']}] #{suministro_id} del paciente #{paciente_id}"
                    )
                    msg_flash = (
                        f"Cobro registrado [{fila['tipo']}]: ${formatear_uyu_decimal(calc['monto_final'])} "
                        f"(Lista ${formatear_uyu_decimal(calc['precio_lista'])} — {etiq_desc}: "
                        f"-${formatear_uyu_decimal(calc['descuento_monto'])})."
                    )
                else:
                    detalle_cobro = (
                        f"Cobró ${formatear_uyu_decimal(calc['monto_final'])} por [{fila['tipo']}] "
                        f"#{suministro_id} del paciente #{paciente_id}"
                    )
                    msg_flash = f"Cobro registrado [{fila['tipo']}]: ${formatear_uyu_decimal(calc['monto_final'])}."
                registrar_auditoria(cursor, request, user, "COBRO_MED", detalle_cobro)
        conn.commit()

    if msg_flash:
        set_flash(request, "msg", msg_flash)
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/paciente/{paciente_id}/venta-mostrador")
def venta_mostrador(
    request: Request,
    paciente_id: int,
    categoria: str = Form(...),
    producto: str = Form(..., min_length=2, max_length=150),
    cantidad: str = Form("1 unidad", min_length=1, max_length=80),
    precio_lista: str = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    if categoria not in CATEGORIAS_MOSTRADOR:
        set_flash(request, "error", "Categoría de producto o servicio inválida.")
        return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

    precio_decimal = parsear_monto_decimal(precio_lista, minimo=Decimal("0.01"), nombre_campo="Precio de lista")
    tarifas = obtener_tarifas()
    producto_limpio = producto.strip()[:150]
    cantidad_limpia = cantidad.strip()[:80] or "1 unidad"

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                   FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                   WHERE p.id = %s LIMIT 1""",
                (paciente_id,),
            )
            prop = cursor.fetchone()
            if not prop:
                raise HTTPException(status_code=404, detail="Paciente no encontrado.")

            plan = calcular_estado_plan(
                prop["tipo_cliente"],
                prop["fecha_ultimo_pago"],
                fecha_alta_socio=prop.get("fecha_alta_socio"),
                sin_carencia=bool(prop.get("sin_carencia")),
                tarifas=tarifas,
            )
            pct_desc, etiq_desc = obtener_descuento_por_rubro(plan, categoria, tarifas=tarifas)
            calc = calcular_precio_con_descuento_socio(
                precio_decimal,
                descuento_pct_override=pct_desc,
                tarifas=tarifas,
            )

            cursor.execute(
                """INSERT INTO suministros_medicamentos
                   (paciente_id, tipo, medicamento, cantidad, veterinario_nombre, estado, origen,
                    precio_lista, descuento_pct, descuento_monto, monto, fecha_cobro, cobrado_por)
                   VALUES (%s, %s, %s, %s, 'Mostrador', 'COBRADO', 'MOSTRADOR', %s, %s, %s, %s, NOW(), %s)""",
                (
                    paciente_id,
                    categoria,
                    cifrar_campo(producto_limpio),
                    cifrar_campo(cantidad_limpia),
                    calc["precio_lista"],
                    calc["descuento_pct"],
                    calc["descuento_monto"],
                    calc["monto_final"],
                    user["nombre_completo"],
                ),
            )
            venta_id = cursor.lastrowid

            if calc["descuento_pct"] > 0:
                detalle = (
                    f"Cobro mostrador #{venta_id} [{categoria}] '{producto_limpio}' ({cantidad_limpia}) "
                    f"paciente #{paciente_id}: ${formatear_uyu_decimal(calc['monto_final'])} "
                    f"(Lista ${formatear_uyu_decimal(calc['precio_lista'])} - {etiq_desc}: "
                    f"-${formatear_uyu_decimal(calc['descuento_monto'])})"
                )
                msg_flash = (
                    f"Cobro registrado [{categoria}]: {producto_limpio} — "
                    f"Total cobrado: ${formatear_uyu_decimal(calc['monto_final'])} "
                    f"(Lista ${formatear_uyu_decimal(calc['precio_lista'])}, {etiq_desc}: "
                    f"-${formatear_uyu_decimal(calc['descuento_monto'])})."
                )
            else:
                detalle = (
                    f"Cobro mostrador #{venta_id} [{categoria}] '{producto_limpio}' ({cantidad_limpia}) "
                    f"paciente #{paciente_id}: ${formatear_uyu_decimal(calc['monto_final'])} ({etiq_desc})"
                )
                msg_flash = (
                    f"Cobro registrado [{categoria}]: {producto_limpio} — "
                    f"Total cobrado: ${formatear_uyu_decimal(calc['monto_final'])}."
                )

            registrar_auditoria(cursor, request, user, "VENTA_MOSTRADOR", detalle)
        conn.commit()

    set_flash(request, "msg", msg_flash)
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/medicamento/{suministro_id}/editar-cobro")
def editar_cobro_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    precio_lista: str = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))
    precio_decimal = parsear_monto_decimal(precio_lista, minimo=CERO, nombre_campo="Precio de lista")
    tarifas = obtener_tarifas()

    msg_flash = ""
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT monto, precio_lista, descuento_pct
                   FROM suministros_medicamentos
                   WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'""",
                (suministro_id, paciente_id),
            )
            previo = cursor.fetchone()
            if previo:
                pct_previo = int(previo.get("descuento_pct") or 0)
                calc = calcular_precio_con_descuento_socio(
                    precio_decimal,
                    descuento_pct_override=pct_previo,
                    tarifas=tarifas,
                )
                # Preservamos `fecha_cobro` original para no alterar el cierre contable y registramos `actualizado_en`
                cursor.execute(
                    """UPDATE suministros_medicamentos
                       SET precio_lista = %s, descuento_pct = %s, descuento_monto = %s,
                           monto = %s, actualizado_en = NOW(), cobrado_por = %s
                       WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'""",
                    (
                        calc["precio_lista"],
                        calc["descuento_pct"],
                        calc["descuento_monto"],
                        calc["monto_final"],
                        user["nombre_completo"],
                        suministro_id,
                        paciente_id,
                    ),
                )
                if cursor.rowcount > 0:
                    anterior_txt = f"${formatear_uyu_decimal(previo['monto'])}" if previo["monto"] is not None else "N/A"
                    extra_desc = (
                        f" (Lista ${formatear_uyu_decimal(calc['precio_lista'])} - {calc['descuento_pct']}%: "
                        f"-${formatear_uyu_decimal(calc['descuento_monto'])})"
                        if calc["descuento_pct"] > 0
                        else ""
                    )
                    registrar_auditoria(
                        cursor,
                        request,
                        user,
                        "EDITAR_COBRO",
                        f"Corrigió cobro #{suministro_id} (paciente #{paciente_id}) de {anterior_txt} "
                        f"a ${formatear_uyu_decimal(calc['monto_final'])}{extra_desc}",
                    )
                    msg_flash = f"Cobro corregido a ${formatear_uyu_decimal(calc['monto_final'])}{extra_desc}."
        conn.commit()

    if msg_flash:
        set_flash(request, "msg", msg_flash)
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/medicamento/{suministro_id}/devolver")
def devolver_cobro_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT monto, medicamento
                   FROM suministros_medicamentos
                   WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'""",
                (suministro_id, paciente_id),
            )
            item = cursor.fetchone()
            if item:
                descifrar_fila(item, ("medicamento",))
                # Preserva fecha_cobro original y registra cuándo se realizó la devolución en actualizado_en
                cursor.execute(
                    """UPDATE suministros_medicamentos
                       SET estado = 'DEVUELTO', actualizado_en = NOW(), cobrado_por = %s
                       WHERE id = %s AND paciente_id = %s AND estado = 'COBRADO'""",
                    (user["nombre_completo"], suministro_id, paciente_id),
                )
                if cursor.rowcount > 0:
                    registrar_auditoria(
                        cursor,
                        request,
                        user,
                        "DEVOLUCION_MED",
                        f"Registró devolución de ${formatear_uyu_decimal(item['monto'])} por suministro "
                        f"#{suministro_id} ('{item['medicamento']}') del paciente #{paciente_id}",
                    )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

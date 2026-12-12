"""Dashboard, búsqueda paginada y gestión de propietarios/pacientes."""

from __future__ import annotations

import math
from datetime import date
from decimal import Decimal

import pymysql
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import DASHBOARD_PER_PAGE, TIPOS_PLAN_OFERTADOS, TIPOS_PLAN_VALIDOS, TIPOS_SOCIO
from app.db import obtener_conexion
from app.security import (
    exigir_sesion_accion,
    exigir_sesion_get,
    pop_flash,
    registrar_auditoria,
    render_template,
    set_flash,
    verificar_csrf,
)
from app.services.boveda import (
    boveda_activa,
    cedula_para_indice,
    cifrar_campo,
    descifrar_campo,
    descifrar_fila,
)
from app.services.planes import (
    CERO,
    calcular_cobro_plan,
    calcular_estado_plan,
    formatear_uyu_entero,
    normalizar_cedula,
    obtener_descuento_por_rubro,
)
from app.services.tarifas import (
    guardar_resumen_cacheado,
    invalidar_cache_resumen,
    obtener_catalogo_planes,
    obtener_resumen_cacheado,
    obtener_tarifas,
)

router = APIRouter()


def _calcular_resumen_admin(cursor, hoy_fecha: date, tarifas: dict) -> dict:
    cacheado = obtener_resumen_cacheado(hoy_fecha)
    if cacheado is not None:
        return cacheado

    if boveda_activa():
        cursor.execute(
            """SELECT pr.id,
                      p.id AS paciente_id,
                      p.nombre AS mascota_nombre,
                      pr.nombre_completo AS dueno,
                      pr.telefono,
                      pr.tipo_cliente,
                      pr.fecha_ultimo_pago,
                      pr.fecha_alta_socio,
                      pr.sin_carencia
               FROM propietarios pr
               INNER JOIN pacientes p ON p.propietario_id = pr.id
               ORDER BY pr.id ASC, p.id ASC"""
        )
        agrupados: dict[int, dict] = {}
        for row in cursor.fetchall():
            pid = row["id"]
            mascota_dec = descifrar_campo(row["mascota_nombre"]) or ""
            if pid not in agrupados:
                agrupados[pid] = {
                    "id": pid,
                    "paciente_id": row["paciente_id"],
                    "mascotas_lista": [mascota_dec],
                    "dueno": descifrar_campo(row["dueno"]) or "",
                    "telefono": descifrar_campo(row["telefono"]) or "",
                    "tipo_cliente": row["tipo_cliente"],
                    "fecha_ultimo_pago": row["fecha_ultimo_pago"],
                    "fecha_alta_socio": row["fecha_alta_socio"],
                    "sin_carencia": row["sin_carencia"],
                }
            else:
                agrupados[pid]["mascotas_lista"].append(mascota_dec)
        filas_prop = [
            {**datos, "mascota": ", ".join(datos["mascotas_lista"])}
            for datos in agrupados.values()
        ]
    else:
        cursor.execute(
            """SELECT pr.id,
                      MIN(p.id) AS paciente_id,
                      GROUP_CONCAT(p.nombre ORDER BY p.id ASC SEPARATOR ', ') AS mascota,
                      pr.nombre_completo AS dueno,
                      pr.telefono,
                      pr.tipo_cliente,
                      pr.fecha_ultimo_pago,
                      pr.fecha_alta_socio,
                      pr.sin_carencia
               FROM propietarios pr
               INNER JOIN pacientes p ON p.propietario_id = pr.id
               GROUP BY pr.id, pr.nombre_completo, pr.telefono, pr.tipo_cliente,
                        pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia"""
        )
        filas_prop = cursor.fetchall()

    socios_vigentes = CERO
    socios_vencidos = CERO
    particulares_30d = CERO
    cant_tolerancia = 0
    cant_morosos = 0
    cant_bajas = 0
    para_avisar = []

    for prop in filas_prop:
        plan = calcular_estado_plan(
            prop["tipo_cliente"],
            prop["fecha_ultimo_pago"],
            hoy=hoy_fecha,
            fecha_alta_socio=prop.get("fecha_alta_socio"),
            sin_carencia=bool(prop.get("sin_carencia")),
            tarifas=tarifas,
        )
        if plan["es_socio"]:
            if plan["estado"] in ("AL_DIA", "TOLERANCIA"):
                socios_vigentes += plan["tarifa"]
                if plan["estado"] == "TOLERANCIA":
                    cant_tolerancia += 1
            else:
                socios_vencidos += plan["saldo_pendiente"]
                if plan["estado"] == "BAJA":
                    cant_bajas += 1
                else:
                    cant_morosos += 1
        elif plan["es_reciente_30d"]:
            particulares_30d += plan["tarifa"]

        if plan["necesita_aviso"]:
            monto_aviso = plan["monto_reactivar"] if plan["estado"] == "BAJA" else plan["tarifa"]
            para_avisar.append(
                {
                    "id": prop["paciente_id"],
                    "mascota": prop["mascota"],
                    "dueno": prop["dueno"],
                    "telefono": prop["telefono"],
                    "tipo_cliente": plan["tipo_cliente"],
                    "plan_nombre": plan["plan_nombre"],
                    "estado": plan["estado"],
                    "dias_restantes": plan["dias_restantes"],
                    "fin_tolerancia": plan["fin_tolerancia"].strftime("%d/%m/%Y") if plan["fin_tolerancia"] else "",
                    "dias_para_baja": plan["dias_para_baja"],
                    "cuotas_adeudadas": plan["cuotas_adeudadas"],
                    "monto": monto_aviso,
                    "orden_aviso": plan["orden_aviso"],
                    "fecha_ultimo_pago": plan["fecha_ultimo_pago"],
                }
            )

    para_avisar.sort(key=lambda item: (item["orden_aviso"], item["fecha_ultimo_pago"]))
    resumen = {
        "socios_vigentes": socios_vigentes,
        "socios_vencidos": socios_vencidos,
        "particulares_30d": particulares_30d,
        "total_vigente": socios_vigentes + particulares_30d,
        "total_pendiente": socios_vencidos,
        "cant_tolerancia": cant_tolerancia,
        "cant_morosos": cant_morosos,
        "cant_bajas": cant_bajas,
        "para_avisar": para_avisar[:50],
    }
    guardar_resumen_cacheado(hoy_fecha, resumen)
    return resumen


@router.get("/", response_class=HTMLResponse)
def inicio(request: Request, q: str = "", tipo: str = "", estado: str = "", page: int = 1):
    user, redir = exigir_sesion_get(request)
    if redir:
        return redir
    if user["rol"] == "SUPERADMIN":
        return RedirectResponse(url="/admin/usuarios", status_code=303)

    msg, error = pop_flash(request)
    termino = q.strip()
    termino_norm = normalizar_cedula(termino)
    pagina = max(1, int(page))
    per_page = DASHBOARD_PER_PAGE

    tipos_filtro_validos = ("SOCIO_TODOS",) + TIPOS_PLAN_VALIDOS
    estados_filtro_validos = ("AL_DIA", "TOLERANCIA", "MOROSO", "BAJA", "CARENCIA", "PARTICULAR")
    tipo_filtro = tipo if (user["rol"] == "ADMIN" and tipo in tipos_filtro_validos) else ""
    estado_filtro = estado if (user["rol"] == "ADMIN" and estado in estados_filtro_validos) else ""

    cifrado_activo = boveda_activa()
    condiciones, parametros = [], []
    if termino and not cifrado_activo:
        like = f"%{termino}%"
        if termino_norm:
            like_norm = f"%{termino_norm}%"
            condiciones.append(
                "(p.nombre LIKE %s OR pr.nombre_completo LIKE %s OR pr.cedula LIKE %s "
                "OR pr.cedula_normalizada LIKE %s OR pr.telefono LIKE %s)"
            )
            parametros.extend([like, like, like, like_norm, like])
        else:
            condiciones.append("(p.nombre LIKE %s OR pr.nombre_completo LIKE %s OR pr.cedula LIKE %s OR pr.telefono LIKE %s)")
            parametros.extend([like, like, like, like])

    if tipo_filtro == "SOCIO_TODOS":
        condiciones.append("pr.tipo_cliente IN ('SOCIO', 'SOCIO_ANUAL_MENSUAL', 'SOCIO_ANUAL_CONTADO')")
    elif tipo_filtro:
        condiciones.append("pr.tipo_cliente = %s")
        parametros.append(tipo_filtro)
    where_sql = f"WHERE {' AND '.join(condiciones)}" if condiciones else ""

    hoy_fecha = date.today()
    tarifas = obtener_tarifas()
    planes_catalogo = obtener_catalogo_planes(tarifas)
    resumen_admin = None
    total_resultados = 0
    total_paginas = 1
    termino_low = termino.lower()

    def _coincide_busqueda_descifrada(p: dict) -> bool:
        if not termino_low:
            return True
        if (
            termino_low in str(p.get("nombre") or "").lower()
            or termino_low in str(p.get("dueno") or "").lower()
            or termino_low in str(p.get("cedula") or "").lower()
            or termino_low in str(p.get("telefono") or "").lower()
        ):
            return True
        if termino_norm and termino_norm in normalizar_cedula(str(p.get("cedula") or "")):
            return True
        return False

    campos_listado = ("nombre", "especie", "raza", "dueno", "cedula", "telefono")
    filtrar_en_python = bool(estado_filtro or (cifrado_activo and termino))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            if user["rol"] == "ADMIN":
                if filtrar_en_python:
                    # Evaluamos todos los candidatos sin tope arbitrario de 500 y paginamos el resultado exacto
                    cursor.execute(
                        f"""SELECT p.id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                                   pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                            FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                            {where_sql} ORDER BY p.id DESC""",
                        tuple(parametros),
                    )
                    filtrados = []
                    for p in cursor.fetchall():
                        if cifrado_activo:
                            descifrar_fila(p, campos_listado)
                            if not _coincide_busqueda_descifrada(p):
                                continue
                        plan = calcular_estado_plan(
                            p["tipo_cliente"],
                            p["fecha_ultimo_pago"],
                            hoy=hoy_fecha,
                            fecha_alta_socio=p.get("fecha_alta_socio"),
                            sin_carencia=bool(p.get("sin_carencia")),
                            tarifas=tarifas,
                        )
                        if estado_filtro:
                            if estado_filtro == "CARENCIA":
                                if not plan["en_carencia"]:
                                    continue
                            elif plan["estado"] != estado_filtro:
                                continue
                        p["plan"] = plan
                        p["tarifa"] = plan["tarifa"]
                        p["saldo_pendiente"] = plan["saldo_pendiente"]
                        p["dias_restantes"] = plan["dias_restantes"]
                        filtrados.append(p)

                    total_resultados = len(filtrados)
                    total_paginas = max(1, math.ceil(total_resultados / per_page))
                    pagina = min(pagina, total_paginas)
                    offset = (pagina - 1) * per_page
                    pacientes = filtrados[offset : offset + per_page]
                else:
                    cursor.execute(
                        f"""SELECT COUNT(*) AS total
                            FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                            {where_sql}""",
                        tuple(parametros),
                    )
                    total_resultados = int(cursor.fetchone()["total"])
                    total_paginas = max(1, math.ceil(total_resultados / per_page))
                    pagina = min(pagina, total_paginas)
                    offset = (pagina - 1) * per_page

                    cursor.execute(
                        f"""SELECT p.id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                                   pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                            FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                            {where_sql} ORDER BY p.id DESC LIMIT %s OFFSET %s""",
                        tuple(parametros) + (per_page, offset),
                    )
                    pacientes = []
                    for p in cursor.fetchall():
                        if cifrado_activo:
                            descifrar_fila(p, campos_listado)
                        plan = calcular_estado_plan(
                            p["tipo_cliente"],
                            p["fecha_ultimo_pago"],
                            hoy=hoy_fecha,
                            fecha_alta_socio=p.get("fecha_alta_socio"),
                            sin_carencia=bool(p.get("sin_carencia")),
                            tarifas=tarifas,
                        )
                        p["plan"] = plan
                        p["tarifa"] = plan["tarifa"]
                        p["saldo_pendiente"] = plan["saldo_pendiente"]
                        p["dias_restantes"] = plan["dias_restantes"]
                        pacientes.append(p)

                resumen_admin = _calcular_resumen_admin(cursor, hoy_fecha, tarifas)
            else:
                if cifrado_activo and termino:
                    cursor.execute(
                        f"""SELECT p.id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                                   pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                            FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                            {where_sql} ORDER BY p.id DESC""",
                        tuple(parametros),
                    )
                    filtrados_vet = []
                    for p in cursor.fetchall():
                        descifrar_fila(p, campos_listado)
                        if not _coincide_busqueda_descifrada(p):
                            continue
                        plan_vet = calcular_estado_plan(
                            p["tipo_cliente"],
                            p["fecha_ultimo_pago"],
                            hoy=hoy_fecha,
                            fecha_alta_socio=p.get("fecha_alta_socio"),
                            sin_carencia=bool(p.get("sin_carencia")),
                            tarifas=tarifas,
                        )
                        filtrados_vet.append(
                            {
                                "id": p["id"],
                                "nombre": p["nombre"],
                                "especie": p["especie"],
                                "raza": p["raza"],
                                "dueno": p["dueno"],
                                "cedula": p["cedula"],
                                "telefono": p["telefono"],
                                "prioridad_urgencia": bool(plan_vet["prioridad_urgencia"]),
                            }
                        )
                    total_resultados = len(filtrados_vet)
                    total_paginas = max(1, math.ceil(total_resultados / per_page))
                    pagina = min(pagina, total_paginas)
                    offset = (pagina - 1) * per_page
                    pacientes = filtrados_vet[offset : offset + per_page]
                else:
                    cursor.execute(
                        f"""SELECT COUNT(*) AS total
                            FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                            {where_sql}""",
                        tuple(parametros),
                    )
                    total_resultados = int(cursor.fetchone()["total"])
                    total_paginas = max(1, math.ceil(total_resultados / per_page))
                    pagina = min(pagina, total_paginas)
                    offset = (pagina - 1) * per_page

                    cursor.execute(
                        f"""SELECT p.id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                                   pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                            FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                            {where_sql} ORDER BY p.id DESC LIMIT %s OFFSET %s""",
                        tuple(parametros) + (per_page, offset),
                    )
                    pacientes = []
                    for p in cursor.fetchall():
                        if cifrado_activo:
                            descifrar_fila(p, campos_listado)
                        plan_vet = calcular_estado_plan(
                            p["tipo_cliente"],
                            p["fecha_ultimo_pago"],
                            hoy=hoy_fecha,
                            fecha_alta_socio=p.get("fecha_alta_socio"),
                            sin_carencia=bool(p.get("sin_carencia")),
                            tarifas=tarifas,
                        )
                        pacientes.append(
                            {
                                "id": p["id"],
                                "nombre": p["nombre"],
                                "especie": p["especie"],
                                "raza": p["raza"],
                                "dueno": p["dueno"],
                                "cedula": p["cedula"],
                                "telefono": p["telefono"],
                                "prioridad_urgencia": bool(plan_vet["prioridad_urgencia"]),
                            }
                        )

    return render_template(
        request,
        "index.html",
        {
            "user": user,
            "pacientes": pacientes,
            "resumen_admin": resumen_admin,
            "tarifas": tarifas,
            "planes_catalogo": planes_catalogo,
            "q": termino,
            "tipo": tipo_filtro,
            "estado": estado_filtro,
            "page": pagina,
            "total_paginas": total_paginas,
            "total_resultados": total_resultados,
            "msg": msg,
            "error": error,
            "hoy": hoy_fecha.isoformat(),
        },
    )


@router.post("/paciente/nuevo")
def crear_paciente(
    request: Request,
    dueno_nombre: str = Form(..., min_length=2, max_length=120),
    dueno_cedula: str = Form(..., min_length=6, max_length=20),
    dueno_telefono: str = Form(..., min_length=4, max_length=30),
    tipo_cliente: str = Form("PAGO_UNICO"),
    fecha_ultimo_pago: date = Form(...),
    incluir_matricula: int = Form(0),
    actualizar_plan_si_existe: int = Form(0),
    nombre: str = Form(..., min_length=1, max_length=80),
    especie: str = Form(..., min_length=2, max_length=50),
    raza: str = Form("Mestizo", max_length=80),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    tarifas = obtener_tarifas()
    tipo_valido = tipo_cliente if tipo_cliente in TIPOS_PLAN_OFERTADOS else "PAGO_UNICO"
    cedula_limpia = dueno_cedula.strip()
    cedula_norm = normalizar_cedula(cedula_limpia)
    if len(cedula_norm) < 6:
        set_flash(request, "error", "La C.I. debe contener al menos 6 caracteres alfanuméricos válidos.")
        return RedirectResponse(url="/", status_code=303)

    dueno_limpio = dueno_nombre.strip()
    tel_limpio = dueno_telefono.strip()
    nombre_limpio = nombre.strip()
    especie_limpia = especie.strip()
    raza_limpia = raza.strip() or "Mestizo"
    paga_matricula = bool(incluir_matricula == 1 and tipo_valido == "SOCIO")
    cobro = calcular_cobro_plan(None, tipo_valido, es_alta=True, incluir_matricula=paga_matricula, tarifas=tarifas)
    fecha_alta_socio = fecha_ultimo_pago if tipo_valido in TIPOS_SOCIO else None
    sin_carencia_flag = 1 if (tipo_valido == "SOCIO_ANUAL_CONTADO" or paga_matricula) else 0

    mantener_plan = False
    plan_conservado_nombre = ""
    cedula_idx = cedula_para_indice(cedula_norm)
    dueno_db = cifrar_campo(dueno_limpio)
    cedula_db = cifrar_campo(cedula_limpia)
    tel_db = cifrar_campo(tel_limpio)
    nombre_db = cifrar_campo(nombre_limpio)
    especie_db = cifrar_campo(especie_limpia)
    raza_db = cifrar_campo(raza_limpia)

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            if boveda_activa():
                cursor.execute(
                    """SELECT id, nombre_completo, tipo_cliente, fecha_ultimo_pago, fecha_alta_socio, sin_carencia
                       FROM propietarios
                       WHERE cedula_normalizada = %s
                       LIMIT 1""",
                    (cedula_idx,),
                )
            else:
                cursor.execute(
                    """SELECT id, nombre_completo, tipo_cliente, fecha_ultimo_pago, fecha_alta_socio, sin_carencia
                       FROM propietarios
                       WHERE cedula_normalizada = %s OR cedula = %s
                       LIMIT 1""",
                    (cedula_norm, cedula_limpia),
                )
            existente = cursor.fetchone()

            if existente:
                propietario_id = existente["id"]
                if actualizar_plan_si_existe == 1:
                    alta_final = existente["fecha_alta_socio"] or fecha_alta_socio
                    sin_carencia_final = 1 if (existente.get("sin_carencia") or sin_carencia_flag) else 0
                    cursor.execute(
                        """UPDATE propietarios
                           SET nombre_completo = %s, cedula = %s, cedula_normalizada = %s, telefono = %s,
                               tipo_cliente = %s, fecha_ultimo_pago = %s, fecha_alta_socio = %s, sin_carencia = %s
                           WHERE id = %s""",
                        (
                            dueno_db,
                            cedula_db,
                            cedula_idx,
                            tel_db,
                            tipo_valido,
                            fecha_ultimo_pago,
                            alta_final,
                            sin_carencia_final,
                            propietario_id,
                        ),
                    )
                else:
                    # Por defecto preservamos el plan existente del propietario y no duplicamos cobro de alta
                    mantener_plan = True
                    plan_actual = calcular_estado_plan(
                        existente["tipo_cliente"],
                        existente["fecha_ultimo_pago"],
                        fecha_alta_socio=existente.get("fecha_alta_socio"),
                        sin_carencia=bool(existente.get("sin_carencia")),
                        tarifas=tarifas,
                    )
                    plan_conservado_nombre = plan_actual["plan_nombre"]
                    cursor.execute(
                        """UPDATE propietarios
                           SET nombre_completo = %s, telefono = %s,
                               cedula_normalizada = COALESCE(NULLIF(cedula_normalizada, ''), %s)
                           WHERE id = %s""",
                        (dueno_db, tel_db, cedula_idx, propietario_id),
                    )
            else:
                cursor.execute(
                    """INSERT INTO propietarios
                       (nombre_completo, cedula, cedula_normalizada, telefono, tipo_cliente,
                        fecha_ultimo_pago, fecha_alta_socio, sin_carencia)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        dueno_db,
                        cedula_db,
                        cedula_idx,
                        tel_db,
                        tipo_valido,
                        fecha_ultimo_pago,
                        fecha_alta_socio,
                        sin_carencia_flag,
                    ),
                )
                propietario_id = cursor.lastrowid

            cursor.execute(
                "INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas) VALUES (%s, %s, %s, %s, '')",
                (propietario_id, nombre_db, especie_db, raza_db),
            )
            paciente_id = cursor.lastrowid

            if mantener_plan:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "CREAR_PACIENTE",
                    f"Agregó mascota #{paciente_id} '{nombre_limpio}' ({especie_limpia}) al propietario existente "
                    f"#{propietario_id} ({dueno_limpio}, C.I. {cedula_limpia}) preservando su plan actual "
                    f"'{plan_conservado_nombre}' sin cobro adicional de alta",
                )
            else:
                detalle_pago = f"Alta de paciente '{nombre_limpio}' — {cobro['plan_nombre']}"
                if cobro["monto_matricula"] > 0:
                    detalle_pago += (
                        f" + Matrícula/Consulta inmediata (${formatear_uyu_entero(cobro['monto_matricula'])}, sin carencia)"
                    )
                elif tipo_valido == "SOCIO" and tarifas["dias_carencia_socio"] > 0:
                    detalle_pago += f" (Carencia {tarifas['dias_carencia_socio']}d en consultas)"
                if cobro["descuento_pct"] > 0:
                    detalle_pago += (
                        f" (Bonificación anual {cobro['descuento_pct']}%: -${formatear_uyu_entero(cobro['descuento_monto'])})"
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
                        0,
                        CERO,
                        cobro["monto_plan"] + cobro["monto_matricula"],
                        cobro["descuento_pct"],
                        cobro["descuento_monto"],
                        cobro["monto_total"],
                        user["nombre_completo"],
                        cifrar_campo(detalle_pago[:255]),
                    ),
                )
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "CREAR_PACIENTE",
                    f"Alta paciente #{paciente_id} '{nombre_limpio}' ({especie_limpia}) - Propietario #{propietario_id}: "
                    f"{dueno_limpio} (C.I. {cedula_limpia}) - {detalle_pago} (${formatear_uyu_entero(cobro['monto_total'])})",
                )
        conn.commit()

    invalidar_cache_resumen()
    if mantener_plan:
        set_flash(
            request,
            "msg",
            f"Mascota '{nombre_limpio}' agregada al propietario existente ({dueno_limpio}). "
            f"Se conservó su plan vigente ({plan_conservado_nombre}) sin registrar un nuevo cobro de alta.",
        )
    else:
        set_flash(
            request,
            "msg",
            f"Paciente '{nombre_limpio}' registrado ({cobro['plan_nombre']}) — "
            f"Total cobrado: ${formatear_uyu_entero(cobro['monto_total'])}",
        )
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/propietario/{propietario_id}/nueva-mascota")
def agregar_mascota_propietario_existente(
    request: Request,
    propietario_id: int,
    nombre: str = Form(..., min_length=1, max_length=80),
    especie: str = Form(..., min_length=2, max_length=50),
    raza: str = Form("Mestizo", max_length=80),
    _csrf: None = Depends(verificar_csrf),
):
    """Agrega una mascota adicional a un propietario ya existente sin tocar su plan ni cobrar alta."""
    user = exigir_sesion_accion(request, ("ADMIN",))

    nombre_limpio = nombre.strip()
    especie_limpia = especie.strip()
    raza_limpia = raza.strip() or "Mestizo"

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, nombre_completo, cedula FROM propietarios WHERE id = %s LIMIT 1", (propietario_id,))
            prop = cursor.fetchone()
            if not prop:
                raise HTTPException(status_code=404, detail="Propietario no encontrado.")
            descifrar_fila(prop, ("nombre_completo", "cedula"))

            cursor.execute(
                "INSERT INTO pacientes (propietario_id, nombre, especie, raza, alergias_notas) VALUES (%s, %s, %s, %s, '')",
                (
                    propietario_id,
                    cifrar_campo(nombre_limpio),
                    cifrar_campo(especie_limpia),
                    cifrar_campo(raza_limpia),
                ),
            )
            nueva_mascota_id = cursor.lastrowid
            registrar_auditoria(
                cursor,
                request,
                user,
                "CREAR_PACIENTE",
                f"Agregó mascota adicional #{nueva_mascota_id} '{nombre_limpio}' ({especie_limpia}) "
                f"al propietario #{propietario_id} ({prop['nombre_completo']}, C.I. {prop['cedula']}) "
                "sin modificar plan ni cobrar alta",
            )
        conn.commit()

    invalidar_cache_resumen()
    set_flash(
        request,
        "msg",
        f"Mascota '{nombre_limpio}' vinculada a {prop['nombre_completo']} conservando su plan actual sin cargos de alta.",
    )
    return RedirectResponse(url=f"/paciente/{nueva_mascota_id}", status_code=303)


@router.post("/paciente/{paciente_id}/editar")
def editar_paciente(
    request: Request,
    paciente_id: int,
    dueno_nombre: str = Form(..., min_length=2, max_length=120),
    dueno_cedula: str = Form(..., min_length=6, max_length=20),
    dueno_telefono: str = Form(..., min_length=4, max_length=30),
    nombre: str = Form(..., min_length=1, max_length=80),
    especie: str = Form(..., min_length=2, max_length=50),
    raza: str = Form("Mestizo", max_length=80),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("ADMIN",))

    cedula_limpia = dueno_cedula.strip()
    cedula_norm = normalizar_cedula(cedula_limpia)
    if len(cedula_norm) < 6:
        set_flash(request, "error", "La C.I. debe contener al menos 6 caracteres alfanuméricos válidos.")
        return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

    cedula_idx = cedula_para_indice(cedula_norm)
    try:
        with obtener_conexion() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT propietario_id FROM pacientes WHERE id = %s", (paciente_id,))
                fila = cursor.fetchone()
                if not fila:
                    raise HTTPException(status_code=404, detail="Paciente no encontrado.")
                propietario_id = fila["propietario_id"]

                if boveda_activa():
                    cursor.execute(
                        """SELECT id, nombre_completo FROM propietarios
                           WHERE cedula_normalizada = %s AND id != %s LIMIT 1""",
                        (cedula_idx, propietario_id),
                    )
                else:
                    cursor.execute(
                        """SELECT id, nombre_completo FROM propietarios
                           WHERE (cedula_normalizada = %s OR cedula = %s) AND id != %s LIMIT 1""",
                        (cedula_norm, cedula_limpia, propietario_id),
                    )
                duplicado = cursor.fetchone()
                if duplicado:
                    descifrar_fila(duplicado, ("nombre_completo",))
                    set_flash(
                        request,
                        "error",
                        f"Ya existe otro propietario registrado con esa C.I. ({duplicado['nombre_completo']}).",
                    )
                    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

                cursor.execute(
                    """UPDATE propietarios
                       SET nombre_completo = %s, cedula = %s, cedula_normalizada = %s, telefono = %s
                       WHERE id = %s""",
                    (
                        cifrar_campo(dueno_nombre.strip()),
                        cifrar_campo(cedula_limpia),
                        cedula_idx,
                        cifrar_campo(dueno_telefono.strip()),
                        propietario_id,
                    ),
                )
                cursor.execute(
                    "UPDATE pacientes SET nombre = %s, especie = %s, raza = %s WHERE id = %s",
                    (
                        cifrar_campo(nombre.strip()),
                        cifrar_campo(especie.strip()),
                        cifrar_campo(raza.strip() or "Mestizo"),
                        paciente_id,
                    ),
                )
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "EDITAR_PACIENTE",
                    f"Editó datos de paciente #{paciente_id} ('{nombre.strip()}', {especie.strip()}) / "
                    f"Propietario #{propietario_id}: {dueno_nombre.strip()} "
                    f"(C.I. {cedula_limpia}, Tel: {dueno_telefono.strip()})",
                )
            conn.commit()
    except pymysql.err.IntegrityError:
        set_flash(request, "error", "Esa C.I. ya pertenece a otro propietario registrado.")
        return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

    invalidar_cache_resumen()
    set_flash(request, "msg", "Datos del paciente y propietario actualizados correctamente.")
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.get("/paciente/{paciente_id}", response_class=HTMLResponse)
def ver_paciente(request: Request, paciente_id: int, ver_todo: int = 0):
    user, redir = exigir_sesion_get(request, roles_permitidos=("ADMIN", "VET"))
    if redir:
        return redir

    msg, error = pop_flash(request)
    tarifas = obtener_tarifas()
    planes_catalogo = obtener_catalogo_planes(tarifas)
    plan_info = None
    cobro_opciones = {}
    pagos_planes = []
    otras_mascotas = []

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            if user["rol"] == "ADMIN":
                cursor.execute(
                    """SELECT p.id, p.propietario_id, p.nombre, p.especie, p.raza, pr.nombre_completo AS dueno,
                              pr.cedula, pr.telefono, pr.tipo_cliente, pr.fecha_ultimo_pago,
                              pr.fecha_alta_socio, pr.sin_carencia
                       FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                       WHERE p.id = %s""",
                    (paciente_id,),
                )
                paciente = cursor.fetchone()
                if not paciente:
                    raise HTTPException(status_code=404, detail="Paciente no encontrado")
                descifrar_fila(paciente, ("nombre", "especie", "raza", "dueno", "cedula", "telefono"))
                plan_info = calcular_estado_plan(
                    paciente["tipo_cliente"],
                    paciente["fecha_ultimo_pago"],
                    fecha_alta_socio=paciente.get("fecha_alta_socio"),
                    sin_carencia=bool(paciente.get("sin_carencia")),
                    tarifas=tarifas,
                )
                paciente["dias_restantes"] = plan_info["dias_restantes"]
                for codigo in TIPOS_PLAN_OFERTADOS:
                    cobro_opciones[codigo] = calcular_cobro_plan(plan_info, codigo, tarifas=tarifas)

                cursor.execute(
                    "SELECT id, nombre, especie FROM pacientes WHERE propietario_id = %s AND id != %s ORDER BY id ASC",
                    (paciente["propietario_id"], paciente_id),
                )
                otras_mascotas = [descifrar_fila(m, ("nombre", "especie")) for m in cursor.fetchall()]

                historias = []
                cursor.execute(
                    """SELECT * FROM suministros_medicamentos
                       WHERE paciente_id = %s
                       ORDER BY (estado = 'PENDIENTE') DESC, COALESCE(fecha_cobro, fecha_suministro) DESC, id DESC
                       LIMIT 100""",
                    (paciente_id,),
                )
                suministros = cursor.fetchall()
                for s in suministros:
                    descifrar_fila(s, ("medicamento", "cantidad"))
                    pct_item, etiq_item = obtener_descuento_por_rubro(plan_info, s["tipo"], tarifas=tarifas)
                    s["desc_pct_aplicable"] = pct_item
                    s["desc_etiqueta"] = etiq_item
                cursor.execute(
                    """SELECT * FROM pagos_planes
                       WHERE propietario_id = %s
                       ORDER BY fecha_pago DESC, id DESC
                       LIMIT 30""",
                    (paciente["propietario_id"],),
                )
                pagos_planes = [descifrar_fila(pp, ("detalle",)) for pp in cursor.fetchall()]
            else:
                cursor.execute(
                    """SELECT p.id, p.propietario_id, p.nombre, p.especie, p.raza, p.alergias_notas,
                              pr.nombre_completo AS dueno, pr.cedula, pr.telefono,
                              pr.tipo_cliente, pr.fecha_ultimo_pago, pr.fecha_alta_socio, pr.sin_carencia
                       FROM pacientes p INNER JOIN propietarios pr ON p.propietario_id = pr.id
                       WHERE p.id = %s""",
                    (paciente_id,),
                )
                fila_vet = cursor.fetchone()
                if not fila_vet:
                    raise HTTPException(status_code=404, detail="Paciente no encontrado")
                descifrar_fila(fila_vet, ("nombre", "especie", "raza", "alergias_notas", "dueno", "cedula", "telefono"))
                plan_vet = calcular_estado_plan(
                    fila_vet["tipo_cliente"],
                    fila_vet["fecha_ultimo_pago"],
                    fecha_alta_socio=fila_vet.get("fecha_alta_socio"),
                    sin_carencia=bool(fila_vet.get("sin_carencia")),
                    tarifas=tarifas,
                )
                paciente = {
                    "id": fila_vet["id"],
                    "propietario_id": fila_vet["propietario_id"],
                    "nombre": fila_vet["nombre"],
                    "especie": fila_vet["especie"],
                    "raza": fila_vet["raza"],
                    "alergias_notas": fila_vet["alergias_notas"] or "",
                    "dueno": fila_vet["dueno"],
                    "cedula": fila_vet["cedula"],
                    "telefono": fila_vet["telefono"],
                    "prioridad_urgencia": bool(plan_vet["prioridad_urgencia"]),
                }
                if ver_todo == 1:
                    cursor.execute(
                        "SELECT * FROM historias_clinicas WHERE paciente_id = %s ORDER BY fecha_consulta DESC, id DESC",
                        (paciente_id,),
                    )
                else:
                    cursor.execute(
                        """SELECT * FROM historias_clinicas
                           WHERE paciente_id = %s AND fecha_consulta >= DATE_SUB(CURDATE(), INTERVAL 5 YEAR)
                           ORDER BY fecha_consulta DESC, id DESC""",
                        (paciente_id,),
                    )
                historias = [
                    descifrar_fila(h, ("motivo", "diagnostico", "tratamiento", "alimento_racion"))
                    for h in cursor.fetchall()
                ]
                cursor.execute(
                    """SELECT id, paciente_id, tipo, medicamento, cantidad, veterinario_nombre, fecha_suministro, estado
                       FROM suministros_medicamentos
                       WHERE paciente_id = %s AND origen = 'CONSULTORIO'
                       ORDER BY (estado = 'PENDIENTE') DESC, fecha_suministro DESC
                       LIMIT 10""",
                    (paciente_id,),
                )
                suministros = [descifrar_fila(s, ("medicamento", "cantidad")) for s in cursor.fetchall()]

    return render_template(
        request,
        "paciente.html",
        {
            "user": user,
            "paciente": paciente,
            "otras_mascotas": otras_mascotas,
            "tarifas": tarifas,
            "plan_info": plan_info,
            "cobro_opciones": cobro_opciones,
            "planes_catalogo": planes_catalogo,
            "pagos_planes": pagos_planes,
            "historias": historias,
            "suministros": suministros,
            "ver_todo": ver_todo,
            "msg": msg,
            "error": error,
            "hoy": date.today().isoformat(),
        },
    )

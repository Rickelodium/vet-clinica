"""Rutas exclusivas del consultorio veterinario (alertas, historias clínicas y suministros)."""

from __future__ import annotations

from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.config import TIPOS_SUMINISTRO_VET
from app.db import obtener_conexion
from app.security import exigir_sesion_accion, registrar_auditoria, set_flash, verificar_csrf
from app.services.boveda import cifrar_campo, descifrar_fila
from app.services.planes import parsear_peso_kg

router = APIRouter()


@router.post("/paciente/{paciente_id}/alerta")
def actualizar_alerta(
    request: Request,
    paciente_id: int,
    alergias_notas: str = Form("", max_length=255),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id FROM pacientes WHERE id = %s LIMIT 1", (paciente_id,))
            if not cursor.fetchone():
                raise HTTPException(status_code=404, detail="Paciente no encontrado.")
            cursor.execute(
                "UPDATE pacientes SET alergias_notas = %s WHERE id = %s",
                (cifrar_campo(alergias_notas.strip()), paciente_id),
            )
            registrar_auditoria(
                cursor,
                request,
                user,
                "EDITAR_ALERTA",
                f"Actualizó alerta médica del paciente #{paciente_id}: '{alergias_notas.strip()}'",
            )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/paciente/{paciente_id}/historia")
def agregar_historia(
    request: Request,
    paciente_id: int,
    fecha_consulta: date = Form(...),
    motivo: str = Form(..., min_length=2, max_length=200),
    diagnostico: str = Form(..., min_length=2),
    tratamiento: str = Form(..., min_length=2),
    peso_kg: Optional[str] = Form(None),
    alimento_racion: Optional[str] = Form(None),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    try:
        peso_valor = parsear_peso_kg(peso_kg)
    except HTTPException as exc:
        set_flash(request, "error", str(exc.detail))
        return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

    alimento_valor = alimento_racion.strip()[:255] if alimento_racion and alimento_racion.strip() else None
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id FROM pacientes WHERE id = %s LIMIT 1", (paciente_id,))
            if not cursor.fetchone():
                raise HTTPException(status_code=404, detail="Paciente no encontrado.")
            cursor.execute(
                """INSERT INTO historias_clinicas
                   (paciente_id, fecha_consulta, motivo, diagnostico, tratamiento, peso_kg, alimento_racion, veterinario_nombre)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    paciente_id,
                    fecha_consulta,
                    cifrar_campo(motivo.strip()),
                    cifrar_campo(diagnostico.strip()),
                    cifrar_campo(tratamiento.strip()),
                    peso_valor,
                    cifrar_campo(alimento_valor),
                    user["nombre_completo"],
                ),
            )
            historia_id = cursor.lastrowid
            registrar_auditoria(
                cursor,
                request,
                user,
                "CREAR_HISTORIA",
                f"Agregó evolución #{historia_id} al paciente #{paciente_id} (Motivo: {motivo.strip()})",
            )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/historia/{historia_id}/editar")
def editar_historia(
    request: Request,
    historia_id: int,
    paciente_id: int = Form(...),
    fecha_consulta: date = Form(...),
    motivo: str = Form(..., min_length=2, max_length=200),
    diagnostico: str = Form(..., min_length=2),
    tratamiento: str = Form(..., min_length=2),
    peso_kg: Optional[str] = Form(None),
    alimento_racion: Optional[str] = Form(None),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    try:
        peso_valor = parsear_peso_kg(peso_kg)
    except HTTPException as exc:
        set_flash(request, "error", str(exc.detail))
        return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

    alimento_valor = alimento_racion.strip()[:255] if alimento_racion and alimento_racion.strip() else None
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """UPDATE historias_clinicas
                   SET fecha_consulta = %s, motivo = %s, diagnostico = %s, tratamiento = %s, peso_kg = %s, alimento_racion = %s
                   WHERE id = %s AND paciente_id = %s""",
                (
                    fecha_consulta,
                    cifrar_campo(motivo.strip()),
                    cifrar_campo(diagnostico.strip()),
                    cifrar_campo(tratamiento.strip()),
                    peso_valor,
                    cifrar_campo(alimento_valor),
                    historia_id,
                    paciente_id,
                ),
            )
            if cursor.rowcount > 0:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "EDITAR_HISTORIA",
                    f"Editó evolución #{historia_id} del paciente #{paciente_id} (Motivo: {motivo.strip()})",
                )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/paciente/{paciente_id}/medicamento")
def suministrar_medicamento(
    request: Request,
    paciente_id: int,
    tipo: List[str] = Form(...),
    medicamento: List[str] = Form(...),
    cantidad: List[str] = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id FROM pacientes WHERE id = %s LIMIT 1", (paciente_id,))
            if not cursor.fetchone():
                raise HTTPException(status_code=404, detail="Paciente no encontrado.")
            for t, med, cant in list(zip(tipo, medicamento, cantidad))[:5]:
                med_limpio = med.strip()[:150]
                cant_limpio = cant.strip()[:80]
                if not med_limpio or not cant_limpio:
                    continue
                tipo_valido = t if t in TIPOS_SUMINISTRO_VET else "Otro"
                cursor.execute(
                    """INSERT INTO suministros_medicamentos (paciente_id, tipo, medicamento, cantidad, veterinario_nombre)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (
                        paciente_id,
                        tipo_valido,
                        cifrar_campo(med_limpio),
                        cifrar_campo(cant_limpio),
                        user["nombre_completo"],
                    ),
                )
                suministro_id = cursor.lastrowid
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "SUMINISTRAR_MED",
                    f"Suministro #{suministro_id} al paciente #{paciente_id}: [{tipo_valido}] {med_limpio} ({cant_limpio})",
                )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/medicamento/{suministro_id}/editar")
def editar_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    tipo: str = Form(...),
    medicamento: str = Form(..., min_length=2, max_length=150),
    cantidad: str = Form(..., min_length=1, max_length=80),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    tipo_valido = tipo if tipo in TIPOS_SUMINISTRO_VET else "Otro"
    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """UPDATE suministros_medicamentos
                   SET tipo = %s, medicamento = %s, cantidad = %s
                   WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'""",
                (
                    tipo_valido,
                    cifrar_campo(medicamento.strip()),
                    cifrar_campo(cantidad.strip()),
                    suministro_id,
                    paciente_id,
                ),
            )
            if cursor.rowcount > 0:
                registrar_auditoria(
                    cursor,
                    request,
                    user,
                    "EDITAR_MED",
                    f"Editó suministro pendiente #{suministro_id} del paciente #{paciente_id}: "
                    f"[{tipo_valido}] {medicamento.strip()} ({cantidad.strip()})",
                )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)


@router.post("/medicamento/{suministro_id}/eliminar")
def eliminar_medicamento(
    request: Request,
    suministro_id: int,
    paciente_id: int = Form(...),
    _csrf: None = Depends(verificar_csrf),
):
    user = exigir_sesion_accion(request, ("VET",))

    with obtener_conexion() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT tipo, medicamento, cantidad FROM suministros_medicamentos
                   WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'""",
                (suministro_id, paciente_id),
            )
            item = cursor.fetchone()
            if item:
                descifrar_fila(item, ("medicamento", "cantidad"))
                cursor.execute(
                    "DELETE FROM suministros_medicamentos WHERE id = %s AND paciente_id = %s AND estado = 'PENDIENTE'",
                    (suministro_id, paciente_id),
                )
                if cursor.rowcount > 0:
                    registrar_auditoria(
                        cursor,
                        request,
                        user,
                        "ELIMINAR_MED",
                        f"Eliminó suministro pendiente #{suministro_id} del paciente #{paciente_id}: "
                        f"[{item['tipo']}] {item['medicamento']} ({item['cantidad']})",
                    )
        conn.commit()
    return RedirectResponse(url=f"/paciente/{paciente_id}", status_code=303)

(function () {
    "use strict";

    function fmtMoney(valor) {
        const num = Number(valor);
        if (!Number.isFinite(num)) return "$0,00";
        return "$" + num.toLocaleString("es-UY", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
        });
    }

    function fmtEntero(valor) {
        const num = Math.round(Number(valor) || 0);
        return "$" + num.toLocaleString("es-UY");
    }

    function escapeHtml(texto) {
        return String(texto || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    // 1) Vista previa en vivo al elegir plan en Alta o Renovación / Reactivación
    function inicializarSelectoresPlan() {
        document.querySelectorAll("select[data-plan-preview]").forEach(function (selectEl) {
            const targetId = selectEl.dataset.planPreview;
            const box = document.getElementById(targetId);
            if (!box) return;

            const matWrapId = selectEl.dataset.matriculaWrap;
            const matCheckId = selectEl.dataset.matriculaCheck;
            const matWrap = matWrapId ? document.getElementById(matWrapId) : null;
            const matCheck = matCheckId ? document.getElementById(matCheckId) : null;

            const precioAnualCfg = Number(selectEl.dataset.anualPrecio || 4320);
            const ahorroAnualCfg = Number(selectEl.dataset.anualAhorro || 1080);
            const descAnualCfg = Number(selectEl.dataset.anualDescPct || 20);
            const descTiendaCfg = Number(selectEl.dataset.tiendaDescPct || 10);
            const descCirugiaCfg = Number(selectEl.dataset.cirugiaDescPct || 15);
            const descUrgenciaCfg = Number(selectEl.dataset.urgenciaDescPct || 50);

            function actualizar() {
                const opt = selectEl.options[selectEl.selectedIndex];
                if (!opt) return;

                const codigo = selectEl.value;
                const nombre = escapeHtml(opt.dataset.nombre || opt.textContent);
                const movimiento = opt.dataset.movimiento || "ALTA";
                const cuotasDeuda = Number(opt.dataset.cuotasDeuda || 0);
                const montoDeuda = Number(opt.dataset.montoDeuda || 0);
                const montoPlan = Number(opt.dataset.montoPlan || 0);
                const descPct = Number(opt.dataset.descPct || 0);
                const descMonto = Number(opt.dataset.descMonto || 0);
                const permiteMatricula = opt.dataset.permiteMatricula === "1";
                const precioMatricula = Number(opt.dataset.precioMatricula || 1600);
                const cobertura = escapeHtml(opt.dataset.cobertura || "");
                const beneficio = escapeHtml(opt.dataset.beneficio || "");
                const esSocio = opt.dataset.esSocio === "1";

                if (matWrap) {
                    matWrap.classList.toggle("is-visible", permiteMatricula);
                    if (!permiteMatricula && matCheck) {
                        matCheck.checked = false;
                    }
                }

                const incluyeMatricula = Boolean(permiteMatricula && matCheck && matCheck.checked);
                const montoMatricula = incluyeMatricula ? precioMatricula : 0;
                const montoTotal = montoDeuda + montoPlan + montoMatricula;

                let html = '<div class="plan-preview-titulo"><strong>' + nombre + "</strong></div>";

                if (movimiento === "REACTIVACION" && montoDeuda > 0) {
                    html +=
                        '<div class="plan-preview-linea">Deuda acumulada (' +
                        cuotasDeuda +
                        " cuota" +
                        (cuotasDeuda === 1 ? "" : "s") +
                        " vencida" +
                        (cuotasDeuda === 1 ? "" : "s") +
                        "): <strong>" +
                        fmtEntero(montoDeuda) +
                        "</strong></div>" +
                        '<div class="plan-preview-linea">Plan / mes en curso: <strong>' +
                        fmtEntero(montoPlan) +
                        "</strong></div>";
                } else if (descPct > 0) {
                    const lista = montoPlan + descMonto;
                    html +=
                        '<div class="plan-preview-linea">Precio normal 12 meses: <s>' +
                        fmtEntero(lista) +
                        "</s> | Bonificación Contado <strong>" +
                        descPct +
                        "% OFF (-" +
                        fmtEntero(descMonto) +
                        ")</strong></div>";
                }

                if (incluyeMatricula) {
                    html +=
                        '<div class="plan-preview-linea">Cuota Socio Mensual: <strong>' +
                        fmtEntero(montoPlan) +
                        "</strong> + Matrícula / Consulta hoy: <strong>" +
                        fmtEntero(montoMatricula) +
                        "</strong> (elimina carencia)</div>";
                }

                html +=
                    '<div class="plan-preview-total">Total a cobrar ahora: <strong>' +
                    fmtEntero(montoTotal) +
                    "</strong></div>";

                if (cobertura) {
                    html += '<div class="plan-preview-meta">Condiciones: ' + cobertura + "</div>";
                }
                if (beneficio) {
                    html += '<div class="plan-preview-meta">Beneficios: ' + beneficio + "</div>";
                }

                if (movimiento === "REACTIVACION") {
                    html +=
                        '<div class="plan-preview-ok">✓ Al registrar este pago el socio recupera de inmediato todos sus derechos.</div>';
                } else if (codigo === "SOCIO_ANUAL_CONTADO") {
                    html +=
                        '<div class="plan-preview-ok">✓ Incluye ' +
                        descAnualCfg +
                        "% OFF anual (-" +
                        fmtEntero(ahorroAnualCfg) +
                        "), sin carencia, " +
                        descTiendaCfg +
                        "% OFF tienda/medicación, <strong>" +
                        descCirugiaCfg +
                        "% OFF en cirugías</strong> y <strong>prioridad + " +
                        descUrgenciaCfg +
                        "% OFF en urgencias</strong>.</div>";
                } else if (codigo === "SOCIO" && incluyeMatricula) {
                    html +=
                        '<div class="plan-preview-ok">✓ Con matrícula abonada queda habilitado para consultas desde hoy + ' +
                        descTiendaCfg +
                        "% OFF en tienda/medicación.</div>";
                } else if (codigo === "PAGO_UNICO" || codigo === "SOCIO") {
                    html +=
                        '<div class="plan-preview-tip">💡 <strong>Sugerencia para ofrecer al cliente:</strong> Con <strong>Socio Anual Contado (' +
                        fmtEntero(precioAnualCfg) +
                        "/año, " +
                        descAnualCfg +
                        "% OFF)</strong> ahorra <strong>" +
                        fmtEntero(ahorroAnualCfg) +
                        "</strong>, entra <strong>sin carencia</strong> y suma beneficios exclusivos: <strong>" +
                        descCirugiaCfg +
                        "% OFF en cirugías</strong> y <strong>prioridad + " +
                        descUrgenciaCfg +
                        "% OFF en urgencias</strong>.</div>";
                } else if (esSocio) {
                    html +=
                        '<div class="plan-preview-ok">✓ Incluye ' +
                        descTiendaCfg +
                        "% OFF en medicación, alimento y juguetes.</div>";
                }

                box.innerHTML = html;

                const btnId = selectEl.dataset.submitBtn;
                if (btnId) {
                    const btn = document.getElementById(btnId);
                    if (btn) {
                        if (movimiento === "REACTIVACION") {
                            btn.textContent = "Reactivar Socio y Cobrar " + fmtEntero(montoTotal);
                        } else if (movimiento === "RENOVACION") {
                            btn.textContent =
                                codigo === "PAGO_UNICO"
                                    ? "Registrar Consulta Particular (" + fmtEntero(montoTotal) + ")"
                                    : "Registrar Pago Hoy (" + fmtEntero(montoTotal) + ")";
                        } else {
                            btn.textContent = "Guardar Paciente (" + fmtEntero(montoTotal) + ")";
                        }
                    }
                }
            }

            selectEl.addEventListener("change", actualizar);
            if (matCheck) {
                matCheck.addEventListener("change", actualizar);
            }
            actualizar();
        });
    }

    // 2) Cálculo en vivo por rubro en caja
    function inicializarCalculadorasCaja() {
        document.querySelectorAll("input[data-caja-calc]").forEach(function (inputEl) {
            const targetId = inputEl.dataset.cajaCalc;
            const out = document.getElementById(targetId);
            if (!out) return;

            const catSelectId = inputEl.dataset.categoriaSelect;
            const catSelect = catSelectId ? document.getElementById(catSelectId) : null;

            const pctTienda = Number(inputEl.dataset.descTiendaPct || inputEl.dataset.descPct || 0);
            const pctCirugia = Number(inputEl.dataset.descCirugiaPct || 0);
            const pctUrgencia = Number(inputEl.dataset.descUrgenciaPct || 0);
            const pctTiendaPotencial = Number(inputEl.dataset.tiendaBasePct || 10);
            const motivoBase = escapeHtml(inputEl.dataset.sinDescMotivo || "Sin descuento de socio (0%)");

            function obtenerReglaActual() {
                const rubro = catSelect ? catSelect.value : (inputEl.dataset.rubro || "Medicación");
                if (rubro === "Cirugía") {
                    return {
                        rubro: rubro,
                        pctActivo: pctCirugia,
                        mostrarSim: false,
                        pctPotencial: 0,
                        etiquetaDesc: "Bonif. Socio Anual Premium — Cirugía " + pctCirugia + "%",
                        motivoSin: "Cobro normal sin bonificación en este rubro",
                        textoSim: "",
                    };
                }
                if (rubro === "Urgencia") {
                    return {
                        rubro: rubro,
                        pctActivo: pctUrgencia,
                        mostrarSim: false,
                        pctPotencial: 0,
                        etiquetaDesc: "Bonif. Socio Anual Premium — Urgencia " + pctUrgencia + "%",
                        motivoSin: "Cobro normal sin bonificación en este rubro",
                        textoSim: "",
                    };
                }
                return {
                    rubro: rubro,
                    pctActivo: pctTienda,
                    mostrarSim: pctTiendaPotencial > 0,
                    pctPotencial: pctTiendaPotencial,
                    etiquetaDesc: "Desc. Socio " + pctTienda + "%",
                    motivoSin: motivoBase,
                    textoSim: "Si fuera Socio al día ahorraría " + pctTiendaPotencial + "%",
                };
            }

            function recalcular() {
                const regla = obtenerReglaActual();
                const raw = parseFloat(String(inputEl.value).replace(",", "."));
                if (!Number.isFinite(raw) || raw <= 0) {
                    if (regla.pctActivo > 0) {
                        out.innerHTML =
                            '<span class="calc-ok">Bonificación activa (<strong>' +
                            escapeHtml(regla.etiquetaDesc) +
                            "</strong>): ingresa el precio de lista para calcular el total automáticamente.</span>";
                    } else {
                        out.innerHTML = '<span class="calc-muted">' + regla.motivoSin + ".</span>";
                    }
                    return;
                }

                const lista = Math.round(raw * 100) / 100;
                if (regla.pctActivo > 0) {
                    const desc = Math.round(lista * regla.pctActivo) / 100;
                    const total = Math.round((lista - desc) * 100) / 100;
                    out.innerHTML =
                        '<span class="calc-linea">Lista: <strong>' +
                        fmtMoney(lista) +
                        "</strong></span> " +
                        '<span class="calc-desc">' +
                        escapeHtml(regla.etiquetaDesc) +
                        ": <strong>-" +
                        fmtMoney(desc) +
                        "</strong></span> " +
                        '<span class="calc-total">A COBRAR: <strong>' +
                        fmtMoney(total) +
                        "</strong></span>";
                } else if (regla.mostrarSim && regla.pctPotencial > 0) {
                    const ahorroPotencial = Math.round(lista * regla.pctPotencial) / 100;
                    const totalSiBeneficio = Math.round((lista - ahorroPotencial) * 100) / 100;
                    out.innerHTML =
                        '<span class="calc-total">A COBRAR: <strong>' +
                        fmtMoney(lista) +
                        "</strong></span> " +
                        '<span class="calc-sim">💡 ' +
                        escapeHtml(regla.textoSim) +
                        ": <strong>" +
                        fmtMoney(ahorroPotencial) +
                        "</strong> (pagaría " +
                        fmtMoney(totalSiBeneficio) +
                        ").</span>";
                } else {
                    out.innerHTML =
                        '<span class="calc-total">A COBRAR: <strong>' +
                        fmtMoney(lista) +
                        "</strong></span>";
                }
            }

            inputEl.addEventListener("input", recalcular);
            if (catSelect) {
                catSelect.addEventListener("change", recalcular);
            }
            recalcular();
        });
    }

    function init() {
        inicializarSelectoresPlan();
        inicializarCalculadorasCaja();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
})();

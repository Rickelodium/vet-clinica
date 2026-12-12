(function () {
    "use strict";

    function initConfirmaciones() {
        document.addEventListener("submit", function (ev) {
            const form = ev.target;
            if (!form || !form.dataset || !form.dataset.confirm) return;
            if (!window.confirm(form.dataset.confirm)) {
                ev.preventDefault();
            }
        });
    }

    function initImpresion() {
        document.querySelectorAll('[data-action="print"]').forEach(function (btn) {
            btn.addEventListener("click", function () {
                window.print();
            });
        });
    }

    function initMedicamentosDinamicos() {
        const contenedor = document.getElementById("contenedor-medicamentos");
        const btnAgregar = document.getElementById("btn-agregar-med");
        if (!contenedor || !btnAgregar) return;

        function actualizarBoton() {
            const filas = contenedor.querySelectorAll(".fila-med").length;
            btnAgregar.disabled = filas >= 5;
            btnAgregar.classList.toggle("is-disabled", filas >= 5);
        }

        function crearFila() {
            const fila = document.createElement("div");
            fila.className = "fila-med";

            const fieldTipo = document.createElement("div");
            fieldTipo.className = "field";
            const select = document.createElement("select");
            select.name = "tipo";
            select.required = true;
            [
                ["Inyección", "Inyección"],
                ["Pastillas", "Pastillas"],
                ["Cirugía", "Cirugía (castración, etc.)"],
                ["Urgencia", "Urgencia"],
                ["Otro", "Otro"],
            ].forEach(function (par) {
                const opt = document.createElement("option");
                opt.value = par[0];
                opt.textContent = par[1];
                select.appendChild(opt);
            });
            fieldTipo.appendChild(select);

            const fieldMed = document.createElement("div");
            fieldMed.className = "field";
            const inputMed = document.createElement("input");
            inputMed.type = "text";
            inputMed.name = "medicamento";
            inputMed.maxLength = 150;
            inputMed.placeholder = "Ej: Vacuna Antirrábica, Amoxicilina...";
            inputMed.required = true;
            fieldMed.appendChild(inputMed);

            const fieldCant = document.createElement("div");
            fieldCant.className = "field";
            const inputCant = document.createElement("input");
            inputCant.type = "text";
            inputCant.name = "cantidad";
            inputCant.maxLength = 80;
            inputCant.placeholder = "Ej: 1 dosis, 10 pastillas";
            inputCant.required = true;
            fieldCant.appendChild(inputCant);

            const btnQuitar = document.createElement("button");
            btnQuitar.type = "button";
            btnQuitar.className = "btn-peligro";
            btnQuitar.textContent = "Quitar";
            btnQuitar.addEventListener("click", function () {
                fila.remove();
                actualizarBoton();
            });

            fila.appendChild(fieldTipo);
            fila.appendChild(fieldMed);
            fila.appendChild(fieldCant);
            fila.appendChild(btnQuitar);
            return fila;
        }

        btnAgregar.addEventListener("click", function () {
            if (contenedor.querySelectorAll(".fila-med").length >= 5) return;
            contenedor.appendChild(crearFila());
            actualizarBoton();
        });

        actualizarBoton();
    }

    function initFrecuenciaRespaldo() {
        const select = document.getElementById("frecuencia");
        const campoFecha = document.getElementById("campo-fecha");
        if (!select || !campoFecha) return;

        function actualizar() {
            campoFecha.classList.toggle("is-hidden", select.value === "DIARIO");
        }
        select.addEventListener("change", actualizar);
        actualizar();
    }

    function initCopiarCodigo() {
        document.querySelectorAll("[data-copy-target]").forEach(function (btn) {
            btn.addEventListener("click", function () {
                const targetId = btn.dataset.copyTarget;
                const el = document.getElementById(targetId);
                const feedback = document.getElementById("copy-feedback");
                if (!el) return;
                const texto = (el.textContent || "").trim();
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(texto).then(function () {
                        if (feedback) feedback.textContent = "✓ Código copiado al portapapeles.";
                    });
                }
            });
        });
    }

    function init() {
        initConfirmaciones();
        initImpresion();
        initMedicamentosDinamicos();
        initFrecuenciaRespaldo();
        initCopiarCodigo();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
})();

(function () {
    "use strict";

    function dibujarGraficaSaldos() {
        const canvas = document.getElementById("graficaSaldos");
        if (!canvas || !canvas.getContext) return;

        const valores = [
            Number(canvas.dataset.sociosVigentes || 0),
            Number(canvas.dataset.sociosVencidos || 0),
            Number(canvas.dataset.unicoVigente || 0),
            Number(canvas.dataset.unicoVencido || 0),
        ];
        const etiquetas = [
            "Socios Al Día",
            "Socios Vencidos",
            "Pago Único Vigente",
            "Pago Único Vencido",
        ];
        const colores = ["#10b981", "#ef4444", "#3b82f6", "#f59e0b"];

        const dpr = window.devicePixelRatio || 1;
        const ancho = Math.max(canvas.parentElement.clientWidth - 4, 280);
        const alto = 210;
        canvas.style.width = ancho + "px";
        canvas.style.height = alto + "px";
        canvas.width = Math.floor(ancho * dpr);
        canvas.height = Math.floor(alto * dpr);

        const ctx = canvas.getContext("2d");
        ctx.scale(dpr, dpr);
        ctx.clearRect(0, 0, ancho, alto);

        const padTop = 26;
        const padRight = 14;
        const padBottom = 42;
        const padLeft = 52;
        const areaW = ancho - padLeft - padRight;
        const areaH = alto - padTop - padBottom;

        const maximoRaw = Math.max(100, ...valores);
        const paso = Math.pow(10, Math.floor(Math.log10(maximoRaw)));
        const maximo = Math.ceil(maximoRaw / paso) * paso;

        // Líneas de grilla y eje Y
        ctx.font = "11px system-ui, sans-serif";
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        const divisiones = 4;
        for (let i = 0; i <= divisiones; i++) {
            const val = (maximo / divisiones) * i;
            const y = padTop + areaH - (areaH * i) / divisiones;
            ctx.strokeStyle = "#334155";
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(padLeft, y);
            ctx.lineTo(padLeft + areaW, y);
            ctx.stroke();

            ctx.fillStyle = "#94a3b8";
            ctx.fillText("$" + Math.round(val).toLocaleString("es-UY"), padLeft - 8, y);
        }

        // Barras
        const slotW = areaW / valores.length;
        const barW = Math.min(56, slotW * 0.56);

        valores.forEach((v, idx) => {
            const h = maximo > 0 ? (v / maximo) * areaH : 0;
            const x = padLeft + slotW * idx + (slotW - barW) / 2;
            const y = padTop + areaH - h;
            const r = Math.min(6, h / 2);

            ctx.fillStyle = colores[idx];
            if (h > 0) {
                ctx.beginPath();
                ctx.moveTo(x, padTop + areaH);
                ctx.lineTo(x, y + r);
                ctx.quadraticCurveTo(x, y, x + r, y);
                ctx.lineTo(x + barW - r, y);
                ctx.quadraticCurveTo(x + barW, y, x + barW, y + r);
                ctx.lineTo(x + barW, padTop + areaH);
                ctx.closePath();
                ctx.fill();
            }

            // Valor sobre barra
            ctx.fillStyle = "#e2e8f0";
            ctx.font = "600 11px system-ui, sans-serif";
            ctx.textAlign = "center";
            ctx.textBaseline = "bottom";
            ctx.fillText("$" + v.toLocaleString("es-UY"), x + barW / 2, Math.max(14, y - 4));

            // Etiqueta en 2 líneas si es larga
            ctx.fillStyle = "#cbd5e1";
            ctx.font = "11px system-ui, sans-serif";
            ctx.textBaseline = "top";
            const partes = etiquetas[idx].split(" ");
            if (partes.length > 2) {
                ctx.fillText(partes.slice(0, 2).join(" "), x + barW / 2, padTop + areaH + 6);
                ctx.fillText(partes.slice(2).join(" "), x + barW / 2, padTop + areaH + 20);
            } else {
                ctx.fillText(etiquetas[idx], x + barW / 2, padTop + areaH + 10);
            }
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", dibujarGraficaSaldos);
    } else {
        dibujarGraficaSaldos();
    }
    window.addEventListener("resize", dibujarGraficaSaldos);
})();

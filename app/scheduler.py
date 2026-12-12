"""Proceso independiente para el scheduler de respaldos en despliegues multi-worker.

Uso:
    python -m app.scheduler
"""

from __future__ import annotations

import signal
import time

from app.config import logger
from app.db import _db_pool, inicializar_base_datos
from app.services.respaldos import ejecutar_respaldo_programado_sync

_ejecutando = True


def _detener(signum, frame) -> None:
    global _ejecutando
    logger.info("Señal %s recibida; deteniendo scheduler de respaldos...", signum)
    _ejecutando = False


def main() -> None:
    signal.signal(signal.SIGTERM, _detener)
    signal.signal(signal.SIGINT, _detener)

    inicializar_base_datos()
    logger.info("Scheduler dedicado de respaldos VetsLAN iniciado (chequeo cada 20s).")
    try:
        while _ejecutando:
            try:
                ejecutar_respaldo_programado_sync()
            except Exception:
                logger.exception("Error en ciclo del scheduler dedicado de respaldos")
            for _ in range(20):
                if not _ejecutando:
                    break
                time.sleep(1)
    finally:
        _db_pool.cerrar_todas()
        logger.info("Scheduler dedicado de respaldos detenido.")


if __name__ == "__main__":
    main()

FROM python:3.12-slim

WORKDIR /app

# Zona horaria local y usuario sin privilegios para evitar correr como root
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
# El esquema SQL viaja en la imagen para que la aplicacion pueda crear el
# esquema base por si misma en cada arranque.
COPY db/ ./db/
RUN mkdir -p /app/backups && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=6s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=5)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

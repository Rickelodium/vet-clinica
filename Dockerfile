FROM python:3.12-slim

WORKDIR /app

# Crear usuario sin privilegios para evitar correr como root.
# El uid/gid 1000 coincide con el usuario del host en la mayoría de las
# instalaciones (ver APP_UID en .env); si el uid ya existe, se cae a un
# usuario libre porque el compose fija el usuario final con `user:`.
RUN useradd -m -u 1000 appuser || useradd -m appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
# El esquema SQL viaja en la imagen para que la aplicación pueda crear el
# esquema base por sí misma en cada arranque.
COPY db/ ./db/
RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=6s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=5)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

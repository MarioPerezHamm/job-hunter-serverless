FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    CV_DIR=/cv

WORKDIR /app

# Dependencias del sistema mínimas para PyNaCl y compilación ligera si se requiere
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copiar código de la aplicación
COPY app ./app

# Copiar las hojas de vida dentro de /cv en el contenedor
COPY cv /cv

# Usuario no-root por seguridad
RUN useradd -m appuser && chown -R appuser:appuser /app /cv
USER appuser

EXPOSE 8080

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]

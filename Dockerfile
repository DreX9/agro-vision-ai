FROM python:3.12-slim

# Dependencias del sistema requeridas por OpenCV y Ultralytics
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Usuario no-root requerido por Hugging Face Spaces
RUN useradd -m -u 1000 user
WORKDIR /app

COPY --chown=user:user requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY --chown=user:user . .

# Asegurar permisos de escritura para descargar el modelo y guardar last_scan.jpg
RUN mkdir -p /app/ml/models && chown -R user:user /app/ml

USER user
ENV HOME=/home/user \
    PATH="/home/user/.local/bin:$PATH" \
    PORT=7860 \
    HOST=0.0.0.0 \
    ENVIRONMENT=production

EXPOSE 7860

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "7860"]

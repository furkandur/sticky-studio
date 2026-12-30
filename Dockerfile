FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8080 \
    U2NET_HOME=/app/.u2net \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    MALLOC_ARENA_MAX=2 \
    STICKY_MAX_WORKERS=2 \
    STICKY_AI_THREADS=2 \
    STICKY_MAX_SOURCE_SIDE=2200

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && mkdir -p /app/.u2net/models/u2netp \
    && python -c "import urllib.request; urllib.request.urlretrieve('https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx', '/app/.u2net/models/u2netp/u2netp.onnx')"

COPY webapp ./webapp

EXPOSE 8080

CMD ["python", "webapp/app.py"]

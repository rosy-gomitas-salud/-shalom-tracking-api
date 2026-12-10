# Imagen ligera para Render Free (512 MB RAM).
# Solo instala "chromium-headless-shell" (sin Chrome completo) para ahorrar disco y RAM.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    MALLOC_ARENA_MAX=2

WORKDIR /app

COPY requirements.txt .
# libatomic1: la necesita el driver Node de Playwright en imágenes slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && pip install -r requirements.txt \
    && playwright install --with-deps --only-shell chromium \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /root/.cache

COPY app ./app

RUN useradd --create-home --uid 1001 appuser \
    && chown -R appuser:appuser /app /ms-playwright
USER appuser

EXPOSE 10000

# Un solo worker: Render Free tiene 512 MB y Chromium se abre bajo demanda.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --proxy-headers --forwarded-allow-ips='*' --timeout-keep-alive 75"]

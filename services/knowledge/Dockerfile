# Knowledge service image. Build from the project root:
#   docker compose build knowledge
# The first steps are the same in all service images, so Docker builds them once and reuses them.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 1. Libraries: the exact versions from the working .venv
COPY docker/requirements.lock.txt /tmp/requirements.lock.txt
RUN pip install -r /tmp/requirements.lock.txt

# 2. Shared packages (ff_auth, ff_observability)
COPY packages /app/packages
RUN pip install --no-deps /app/packages/ff_observability /app/packages/ff_auth

# 3. Non-root user and writable data folders (owned by that user before any volume is mounted)
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data/files /data/cold \
    && chown -R app:app /data

# 4. The service itself, at the same relative place as in the repo (settings.py path logic stays the same)
COPY services/knowledge /app/services/knowledge
WORKDIR /app/services/knowledge
USER app

# Uploaded files (STORAGE_DIR=/data/files) when STORAGE_BACKEND=local
VOLUME ["/data/files"]

EXPOSE 8002
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/health/live', timeout=2)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]

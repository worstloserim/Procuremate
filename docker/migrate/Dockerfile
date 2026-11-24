# One-off "migrate" image: runs `alembic upgrade head` for every service, then exits.
# Same first steps as the service images, so Docker reuses those layers.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY docker/requirements.lock.txt /tmp/requirements.lock.txt
RUN pip install -r /tmp/requirements.lock.txt

COPY packages /app/packages
RUN pip install --no-deps /app/packages/ff_observability /app/packages/ff_auth

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data/files /data/cold \
    && chown -R app:app /data

# All five services (alembic.ini + migrations/ + app.models + app.settings of each)
COPY services/identity /app/services/identity
COPY services/knowledge /app/services/knowledge
COPY services/chat /app/services/chat
COPY services/human_support /app/services/human_support
COPY services/p2p /app/services/p2p
COPY docker/migrate/migrate.sh /app/migrate.sh

USER app
CMD ["sh", "/app/migrate.sh"]

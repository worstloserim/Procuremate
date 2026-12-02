import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from ff_auth import add_auth_error_handler
from ff_observability import pipeline_events
from ff_observability.observability import setup_observability

from app.api.admin import router as admin_router
from app.api.documents import router as documents_router
from app.api.errors import add_error_handlers
from app.api.search import router as search_router
from app.core.wiring import store
from app.db import engine, ping_database
from app.ingestion.embedder import embedder
from app.settings import get_settings
from app.core.telemetry import install_telemetry

settings = get_settings()
log = logging.getLogger("knowledge")


async def check_database() -> None:
    await ping_database(engine)


async def check_storage() -> None:
    await store.ping()


async def check_ollama() -> None:
    await embedder.ping()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    log.info("knowledge_starting", extra={"storage_dir": str(settings.storage_dir)})
    # P5 pipeline monitor: off by default (no Redis connection is made then)
    await pipeline_events.start("knowledge", enabled=settings.pipeline_view_enabled, redis_url=settings.redis_url)
    yield
    await pipeline_events.stop()
    await engine.dispose()
    log.info("knowledge_stopped")


app = FastAPI(title="knowledge", lifespan=lifespan)
setup_observability(
    app,
    settings.service_name,
    settings.log_level,
    checks={"database": check_database, "storage": check_storage, "ollama": check_ollama},
)
install_telemetry(app)  # secret masking, business + HTTP metrics (app/core/telemetry.py)
add_auth_error_handler(app)
add_error_handlers(app)
app.include_router(documents_router)
app.include_router(search_router)
app.include_router(admin_router)

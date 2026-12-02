import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from ff_auth import add_auth_error_handler
from ff_observability import pipeline_events
from ff_observability.observability import setup_observability

from app.api.admin import router as admin_router
from app.api.pipeline import router as pipeline_router
from app.api.chat import router as chat_router
from app.api.errors import add_error_handlers
from app.api.internal import add_service_key_handler
from app.api.internal import router as internal_router
from app.core.wiring import settings
from app.db import engine, ping_database
from app.core.telemetry import install_telemetry

log = logging.getLogger("chat")


async def check_database() -> None:
    await ping_database(engine)


def warn_missing_prices() -> list[str]:
    """C0: a model in a fallback chain without a price in LLM_PRICES_INR is never a silent 0 (its cost is NULL);
    the startup log names it (model names only) and the Usage & cost page shows the same list."""
    from app.api.admin import chain_models
    from app.llm import usage
    missing = usage.missing_prices(chain_models())
    if missing:
        log.warning("llm_price_missing", extra={"models": missing})
    return missing


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("chat_starting", extra={"light_model": settings.groq_light_model,
                                     "heavy_model": settings.groq_heavy_model,
                                     "cache": settings.cache_enabled})
    warn_missing_prices()
    # P5 pipeline monitor: off by default (no Redis connection is made then)
    await pipeline_events.start("chat", enabled=settings.pipeline_view_enabled, redis_url=settings.redis_url)
    yield
    await pipeline_events.stop()
    await engine.dispose()
    log.info("chat_stopped")


app = FastAPI(title="chat", lifespan=lifespan)
setup_observability(app, settings.service_name, settings.log_level, checks={"database": check_database})
install_telemetry(app)  # secret masking, business + HTTP metrics (app/core/telemetry.py)
add_auth_error_handler(app)
add_error_handlers(app)
app.include_router(chat_router)
app.include_router(admin_router)
app.include_router(pipeline_router)   # P5: pipeline monitor (404 unless PIPELINE_VIEW_ENABLED)
add_service_key_handler(app)
app.include_router(internal_router)  # P2.2: P2P's quote reader (X-Service-Key only; blocked at the gateway)

import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from ff_auth import add_auth_error_handler
from ff_observability.observability import setup_observability

from app.api.admin import router as admin_router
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("chat_starting", extra={"light_model": settings.groq_light_model,
                                     "heavy_model": settings.groq_heavy_model,
                                     "cache": settings.cache_enabled})
    yield
    await engine.dispose()
    log.info("chat_stopped")


app = FastAPI(title="chat", lifespan=lifespan)
setup_observability(app, settings.service_name, settings.log_level, checks={"database": check_database})
install_telemetry(app)  # secret masking, business + HTTP metrics (app/core/telemetry.py)
add_auth_error_handler(app)
add_error_handlers(app)
app.include_router(chat_router)
app.include_router(admin_router)
add_service_key_handler(app)
app.include_router(internal_router)  # P2.2: P2P's quote reader (X-Service-Key only; blocked at the gateway)

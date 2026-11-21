import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from ff_auth import add_auth_error_handler
from ff_observability.observability import setup_observability

from app.api.errors import add_error_handlers
from app.api.handoffs import router as handoffs_router
from app.core.telemetry import install_telemetry
from app.db import engine, ping_database
from app.settings import get_settings

settings = get_settings()
log = logging.getLogger("human_support")


async def check_database() -> None:
    await ping_database(engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("human_support_starting", extra={"claim_lease_minutes": settings.claim_lease_minutes})
    yield
    await engine.dispose()
    log.info("human_support_stopped")


app = FastAPI(title="human_support", lifespan=lifespan)
setup_observability(app, settings.service_name, settings.log_level, checks={"database": check_database})
install_telemetry(app)
add_auth_error_handler(app)
add_error_handlers(app)
app.include_router(handoffs_router)

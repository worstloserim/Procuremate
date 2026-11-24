import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from ff_auth import add_auth_error_handler
from ff_observability.observability import setup_observability

from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.errors import add_error_handlers
from app.api.internal import router as internal_router
from app.api.users import router as users_router
from app.core.tokens import signing_key
from app.db import engine, ping_database
from app.settings import get_settings
from app.core.telemetry import install_telemetry

settings = get_settings()
log = logging.getLogger("identity")


async def check_database() -> None:
    await ping_database(engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    key = signing_key()  # read the key now: a bad key stops the start
    log.info("identity_starting", extra={"jwt_kid": key.kid})
    yield
    await engine.dispose()
    log.info("identity_stopped")


app = FastAPI(title="identity", lifespan=lifespan)
setup_observability(app, settings.service_name, settings.log_level, checks={"database": check_database})
install_telemetry(app)  # secret masking, business + HTTP metrics (app/core/telemetry.py)
add_auth_error_handler(app)
add_error_handlers(app)
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(admin_router)
app.include_router(internal_router)

"""P2P service (port 8005). P1.3a: master data admin APIs (/master/...) and the partner list (/my/projects).
No CORS: the React app reaches every service through the Vite proxy / Nginx (DESIGN.md)."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from ff_auth import add_auth_error_handler
from ff_observability.observability import setup_observability

from app.api import master_data, partner
from app.api.errors import add_error_handlers
from app.core.telemetry import install_telemetry
from app.db import engine, ping_database
from app.settings import get_settings

settings = get_settings()
log = logging.getLogger("p2p")


async def check_database() -> None:
    await ping_database(engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("p2p_starting", extra={"mail_mode": settings.mail_mode, "time_scale": settings.time_scale})
    yield
    await engine.dispose()
    log.info("p2p_stopped")


app = FastAPI(title="p2p", lifespan=lifespan)
setup_observability(app, settings.service_name, settings.log_level, checks={"database": check_database})
install_telemetry(app)
add_auth_error_handler(app)
add_error_handlers(app)
app.include_router(master_data.router)
app.include_router(partner.router)

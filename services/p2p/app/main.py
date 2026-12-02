"""P2P service (port 8005). P1.3: master data admin APIs (/master/...) and the partner list (/my/projects).
P1.4: purchase requests for the Chat service (/internal/...), tickets (/tickets/...), /my/tickets.
P1.6: partner approval (/approvals/...) and the read-only mail simulator (/mail/simulator/messages).
No CORS: the React app reaches every service through the Vite proxy / Nginx (DESIGN.md)."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from ff_auth import add_auth_error_handler
from ff_observability import pipeline_events
from ff_observability.observability import setup_observability

from app.api import approvals, audit, internal, mail, master_data, partner, tickets
from app.api.errors import add_error_handlers
from app.core.collector import P2PCollector, register, unregister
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
    collector = None
    if settings.p2p_metrics_collector:      # P4.2: read-only gauges; only the advisory-lock holder exports them
        collector = P2PCollector(engine, settings)
        register(collector)
        await collector.start()
    # P5 pipeline monitor: off by default (no Redis connection is made then)
    await pipeline_events.start("p2p", enabled=settings.pipeline_view_enabled, redis_url=settings.redis_url)
    yield
    await pipeline_events.stop()
    if collector is not None:
        await collector.stop()
        unregister()
    await engine.dispose()
    log.info("p2p_stopped")


app = FastAPI(title="p2p", lifespan=lifespan)
setup_observability(app, settings.service_name, settings.log_level, checks={"database": check_database})
install_telemetry(app)
add_auth_error_handler(app)
add_error_handlers(app)
app.include_router(master_data.router)
app.include_router(partner.router)
app.include_router(internal.router)   # P1.4: Chat service only (X-Service-Key + employee token)
app.include_router(tickets.router)    # P1.4: finance agents and procurement
app.include_router(approvals.router)  # P1.6: Approvals tab (partners)
app.include_router(mail.router)       # P1.6: read-only Mail simulator page (admins)
app.include_router(audit.router)      # C2: read-only audit trail (auditor only)

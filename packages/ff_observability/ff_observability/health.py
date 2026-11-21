import logging
from typing import Awaitable, Callable

from fastapi import APIRouter, Response

log = logging.getLogger("ff.health")

# A check is an async function that returns normally if all is well,
# and raises an error if the dependency is not working.
Check = Callable[[], Awaitable[None]]


def make_health_router(checks: dict[str, Check] | None = None) -> APIRouter:
    """Build the two health URLs. Each service passes in its own checks."""
    router = APIRouter(tags=["health"])
    checks = checks or {}

    @router.get("/health/live")
    async def live():
        return {"status": "alive"}

    @router.get("/health/ready")
    async def ready(response: Response):
        results: dict[str, str] = {}
        for name, check in checks.items():
            try:
                await check()
                results[name] = "ok"
            except Exception:
                # Log which check failed, but never put the error text in the reply.
                log.warning("readiness_check_failed", extra={"check": name})
                results[name] = "failing"

        all_ok = all(value == "ok" for value in results.values())
        if not all_ok:
            response.status_code = 503
        return {"status": "ready" if all_ok else "not_ready", "checks": results}

    return router
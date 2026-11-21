from fastapi import FastAPI

from ff_observability.health import Check, make_health_router
from ff_observability.logging_setup import setup_logging
from ff_observability.metrics import MetricsMiddleware, make_metrics_router
from ff_observability.middleware import RequestIdMiddleware


def setup_observability(
    app: FastAPI,
    service: str,
    log_level: str = "INFO",
    checks: dict[str, Check] | None = None,
) -> None:
    """One call that gives a service logs, request ids, health and metrics."""
    setup_logging(service, log_level)
    app.add_middleware(MetricsMiddleware, service=service)
    app.add_middleware(RequestIdMiddleware)  # added last, so it runs first
    app.include_router(make_health_router(checks))
    app.include_router(make_metrics_router())
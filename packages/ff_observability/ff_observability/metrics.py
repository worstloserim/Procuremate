import time

from fastapi import APIRouter, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.middleware.base import BaseHTTPMiddleware

REQUESTS = Counter(
    "ff_http_requests_total",
    "Number of HTTP requests",
    ["service", "method", "route", "status"],
)
DURATION = Histogram(
    "ff_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["service", "method", "route"],
)


class MetricsMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, service: str):
        super().__init__(app)
        self.service = service

    async def dispatch(self, request, call_next):
        start = time.perf_counter()
        status = 500  # if the request crashes, we count it as a 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            route_path = getattr(route, "path", "unmatched")
            REQUESTS.labels(self.service, request.method, route_path, str(status)).inc()
            DURATION.labels(self.service, request.method, route_path).observe(
                time.perf_counter() - start
            )


def make_metrics_router() -> APIRouter:
    router = APIRouter()

    @router.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return router
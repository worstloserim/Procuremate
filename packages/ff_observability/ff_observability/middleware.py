import logging
import re
import time

from starlette.middleware.base import BaseHTTPMiddleware

from ff_observability.request_id import new_request_id, set_request_id

log = logging.getLogger("ff.http")

# Accept only ids that look normal (letters, digits, dashes, 8 to 64 characters).
_VALID_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        incoming = request.headers.get("X-Request-ID", "")
        request_id = incoming if _VALID_ID.match(incoming) else new_request_id()
        set_request_id(request_id)

        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            log.exception(
                "request_failed",
                extra={"method": request.method, "path": request.url.path},
            )
            raise

        duration_ms = round((time.perf_counter() - start) * 1000)
        response.headers["X-Request-ID"] = request_id
        log.info(
            "request_finished",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response
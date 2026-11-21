"""Python ke errors → design ka ek jaisa error jawab: {code, message, request_id}."""
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from ff_observability.request_id import get_request_id
from sqlalchemy.exc import DBAPIError

from app.services.admin_service import AdminError
from app.services.auth_service import InvalidCredentials, InvalidToken
from app.settings import get_settings

log = logging.getLogger("identity.errors")


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "request_id": get_request_id()},
    )


def add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(InvalidCredentials)
    async def invalid_credentials(request: Request, exc: InvalidCredentials) -> JSONResponse:
        s = get_settings()
        return error_response(
            401, "invalid_credentials",
            f"Email or password is wrong. After {s.max_failed_logins} failed tries "
            f"the account is locked for {s.lock_minutes} minutes.",
        )

    @app.exception_handler(InvalidToken)
    async def invalid_token(request: Request, exc: InvalidToken) -> JSONResponse:
        return error_response(401, "invalid_token", "Please sign in again.")

    @app.exception_handler(AdminError)
    async def admin_error(request: Request, exc: AdminError) -> JSONResponse:
        return error_response(exc.status, exc.code, exc.message)

    @app.exception_handler(DBAPIError)
    async def database_unavailable(request: Request, exc: DBAPIError) -> JSONResponse:
        log.exception("database_error")
        return error_response(
            503, "service_unavailable", "The service is temporarily unavailable. Please try again."
        )

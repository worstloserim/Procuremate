"""One error shape for every P2P answer: {code, message, request_id} (+ details when useful).
Same shape as the other services' app/api/errors.py."""
import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from ff_observability.request_id import get_request_id
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.clients.identity import IdentityUnavailable
from app.masterdata.csv_import import CsvInvalid
from app.masterdata.service import MasterDataError

log = logging.getLogger("p2p.errors")

CODES = {403: "forbidden", 404: "not_found", 409: "conflict", 413: "too_large", 422: "invalid_request"}


def error_response(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"code": code, "message": message, "request_id": get_request_id(), **extra})


def add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(MasterDataError)
    async def master_data_error(request: Request, exc: MasterDataError) -> JSONResponse:
        return error_response(exc.status, exc.code, exc.message, **({"details": exc.details} if exc.details else {}))

    @app.exception_handler(CsvInvalid)
    async def csv_invalid(request: Request, exc: CsvInvalid) -> JSONResponse:
        return error_response(422, "csv_invalid", "The file was not imported. Fix every row listed and upload "
                                                  "it again; nothing was saved.", errors=exc.errors)

    @app.exception_handler(IdentityUnavailable)
    async def identity_down(request: Request, exc: IdentityUnavailable) -> JSONResponse:
        # Fail closed: the partner or finance agent check could not run, so nothing was saved.
        log.warning("identity_unavailable", extra={"reason": str(exc)})
        return error_response(503, "identity_unavailable",
                              "The check in Identity (partner or finance agent) is temporarily unavailable. "
                              "Nothing was saved; please try again.")

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
        return error_response(422, "invalid_fields", "Some fields are not valid.", details={"errors": errors})

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return error_response(exc.status_code, CODES.get(exc.status_code, "error"), str(exc.detail))

    @app.exception_handler(IntegrityError)
    async def conflict(request: Request, exc: IntegrityError) -> JSONResponse:
        # Last guard (two saves at the same time hit a UNIQUE index); the normal path checks first.
        log.warning("integrity_conflict")
        return error_response(409, "conflict", "This conflicts with a saved record (same code or GSTIN). "
                                               "Reload and try again.")

    @app.exception_handler(DBAPIError)
    async def database_down(request: Request, exc: DBAPIError) -> JSONResponse:
        log.exception("database_error")
        return error_response(503, "service_unavailable", "The service is temporarily unavailable.")

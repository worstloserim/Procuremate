import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from ff_observability.request_id import get_request_id
from sqlalchemy.exc import DBAPIError

from app.ingestion.embedder import EmbeddingUnavailable

log = logging.getLogger("knowledge.errors")


def error_response(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "request_id": get_request_id()},
    )


CODES = {413: "file_too_large", 415: "unsupported_file", 422: "invalid_request", 404: "not_found"}


def add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return error_response(exc.status_code, CODES.get(exc.status_code, "error"), str(exc.detail))

    @app.exception_handler(EmbeddingUnavailable)
    async def embeddings_down(request: Request, exc: EmbeddingUnavailable) -> JSONResponse:
        log.warning("embedding_unavailable")
        return error_response(503, "service_unavailable", "Search is temporarily unavailable.")

    @app.exception_handler(DBAPIError)
    async def database_down(request: Request, exc: DBAPIError) -> JSONResponse:
        log.exception("database_error")
        return error_response(503, "service_unavailable", "The service is temporarily unavailable.")

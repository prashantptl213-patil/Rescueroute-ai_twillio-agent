"""Centralized exception handling.

Clients receive a stable error shape and never see stack traces or internal
messages; full details go to the structured log with the request ID.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.utils.logging import get_logger

log = get_logger("app.errors")


class AppError(Exception):
    """Base class for expected, client-safe application errors."""

    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code


class DependencyUnavailableError(AppError):
    status_code = 503
    code = "dependency_unavailable"


def _body(code: str, message: str, request: Request) -> dict[str, object]:
    request_id = getattr(request.state, "request_id", None)
    return {"error": {"code": code, "message": message, "request_id": request_id}}


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        log.warning("app.error", code=exc.code, path=request.url.path, message=exc.message)
        return JSONResponse(_body(exc.code, exc.message, request), status_code=exc.status_code)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return JSONResponse(
            _body(f"http_{exc.status_code}", message, request),
            status_code=exc.status_code,
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Field locations and messages only; never echo the submitted values back.
        details = [{"loc": list(e.get("loc", [])), "msg": e.get("msg")} for e in exc.errors()]
        body = _body("validation_error", "Request validation failed", request)
        body["error"]["details"] = details  # type: ignore[index]
        return JSONResponse(body, status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled.error", path=request.url.path, error_type=type(exc).__name__)
        return JSONResponse(_body("internal_error", "Internal server error", request), status_code=500)

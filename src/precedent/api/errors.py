"""RFC 9457 problem-details responses for every error path."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from precedent.domain.errors import (
    AuthenticationError,
    NotFoundError,
    PermissionDeniedError,
    PrecedentError,
    ProviderError,
    RateLimitedError,
    SupersededError,
    ValidationError,
)
from precedent.observability.logging import get_logger

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

log = get_logger(__name__)

PROBLEM_JSON = "application/problem+json"

_STATUS: dict[type[PrecedentError], tuple[int, str]] = {
    NotFoundError: (404, "Not found"),
    ValidationError: (422, "Invalid request"),
    AuthenticationError: (401, "Unauthenticated"),
    PermissionDeniedError: (403, "Forbidden"),
    RateLimitedError: (429, "Too many requests"),
    SupersededError: (409, "Conflict"),
    ProviderError: (503, "Model provider unavailable"),
}


def problem(
    request: Request,
    *,
    status: int,
    code: str,
    title: str,
    detail: str,
    headers: dict[str, str] | None = None,
    errors: list[Any] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"urn:precedent:problem:{code}",
        "title": title,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
        "request_id": structlog.contextvars.get_contextvars().get("request_id"),
    }
    if errors is not None:
        body["errors"] = errors
    return JSONResponse(
        jsonable_encoder(body), status_code=status, media_type=PROBLEM_JSON, headers=headers
    )


async def _precedent_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, PrecedentError)  # noqa: S101 - registered for this type only
    status, title = next(
        (value for cls, value in _STATUS.items() if isinstance(exc, cls)), (500, "Internal error")
    )
    headers: dict[str, str] = {}
    if isinstance(exc, AuthenticationError):
        headers["WWW-Authenticate"] = 'Bearer realm="precedent"'
    if isinstance(exc, RateLimitedError):
        headers["Retry-After"] = str(exc.retry_after_s)
    if status >= 500:
        log.warning("request.provider_error", error=exc.message)
    return problem(
        request, status=status, code=exc.code, title=title, detail=exc.message, headers=headers
    )


async def _validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    errors = [
        {"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
        for e in exc.errors()
    ]
    return problem(
        request,
        status=422,
        code="validation_error",
        title="Invalid request",
        detail="The request body or parameters failed validation.",
        errors=errors,
    )


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101
    return problem(
        request,
        status=exc.status_code,
        code=f"http_{exc.status_code}",
        title=str(exc.detail) if exc.status_code < 500 else "Error",
        detail=str(exc.detail),
        headers=dict(exc.headers or {}),
    )


async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    log.exception("request.unhandled_error", error_type=type(exc).__name__)
    return problem(
        request,
        status=500,
        code="internal_error",
        title="Internal error",
        detail="An unexpected error occurred. Quote the request_id when reporting it.",
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(PrecedentError, _precedent_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(Exception, _unhandled)

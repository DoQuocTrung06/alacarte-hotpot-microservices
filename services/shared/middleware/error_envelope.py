"""Standardized FastAPI exception handlers returning nested error envelopes."""

import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from shared.middleware.error_body import ErrorBody
from shared.middleware.error_detail import ErrorDetail
from shared.middleware.error_response import ErrorResponse

logger = logging.getLogger(__name__)

_STATUS_CODE_MAP: dict[int, str] = {
    status.HTTP_400_BAD_REQUEST: "BAD_REQUEST",
    status.HTTP_401_UNAUTHORIZED: "UNAUTHORIZED",
    status.HTTP_403_FORBIDDEN: "FORBIDDEN",
    status.HTTP_404_NOT_FOUND: "NOT_FOUND",
    status.HTTP_409_CONFLICT: "CONFLICT",
    status.HTTP_422_UNPROCESSABLE_CONTENT: "VALIDATION_ERROR",
    status.HTTP_429_TOO_MANY_REQUESTS: "RATE_LIMITED",
    status.HTTP_502_BAD_GATEWAY: "UPSTREAM_ERROR",
    status.HTTP_503_SERVICE_UNAVAILABLE: "SERVICE_UNAVAILABLE",
    status.HTTP_504_GATEWAY_TIMEOUT: "UPSTREAM_TIMEOUT",
}


def _extract_request_id(request: Request) -> str | None:
    """Safely extract string request_id from request state."""
    raw = getattr(request.state, "request_id", None)
    return str(raw) if raw is not None else None


def create_error_response(
    request: Request,
    code: str,
    message: str,
    status_code: int,
    details: dict[str, object] | None = None,
) -> JSONResponse:
    """Build a standardized nested JSON error envelope."""
    envelope = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            request_id=_extract_request_id(request),
            details=details or {},
        )
    )
    return JSONResponse(
        status_code=status_code,
        content=envelope.model_dump(mode="json"),
    )


async def validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle FastAPI/Pydantic validation errors with 422 status."""
    if not isinstance(exc, RequestValidationError):
        raise exc
    field_errors = [
        ErrorDetail(
            code="VALIDATION_ERROR",
            message=str(err["msg"]),
            field=".".join(str(loc) for loc in err["loc"]),
        ).model_dump(mode="json")
        for err in exc.errors()
    ]
    return create_error_response(
        request,
        code="VALIDATION_ERROR",
        message="Request validation failed",
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        details={"fields": field_errors},
    )


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle HTTP exceptions with stable error codes and safe details."""
    if not isinstance(exc, StarletteHTTPException):
        raise exc

    default_code = _STATUS_CODE_MAP.get(exc.status_code, "HTTP_ERROR")
    raw_detail: object = exc.detail
    if isinstance(raw_detail, dict):
        code = str(raw_detail.get("code", default_code))
        message = str(raw_detail.get("message", "Request failed"))
        raw_extra = raw_detail.get("details")
        details: dict[str, object] = (
            {str(k): v for k, v in raw_extra.items()} if isinstance(raw_extra, dict) else {}
        )
    else:
        code = default_code
        message = str(raw_detail) if raw_detail is not None else "Request failed"
        details = {}

    return create_error_response(
        request,
        code=code,
        message=message,
        status_code=exc.status_code,
        details=details,
    )


async def integrity_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle database unique/integrity constraint violations with 409 Conflict."""
    if not isinstance(exc, IntegrityError):
        raise exc
    return create_error_response(
        request,
        code="CONFLICT",
        message="A record with this value already exists",
        status_code=status.HTTP_409_CONFLICT,
        details={"reason": "DUPLICATE_ENTRY"},
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle unexpected server errors without leaking internal stack traces."""
    logger.exception("Unhandled exception for request_id=%s", _extract_request_id(request))
    return create_error_response(
        request,
        code="INTERNAL_SERVER_ERROR",
        message="Internal server error",
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def register_error_handlers(app: FastAPI) -> None:
    """Register standardized exception handlers on a FastAPI application."""
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(IntegrityError, integrity_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)

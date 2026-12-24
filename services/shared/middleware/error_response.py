"""ErrorResponse definition matching INTEGRATION_SECURITY.md §2.2."""

from pydantic import BaseModel

from shared.middleware.error_body import ErrorBody


class ErrorResponse(BaseModel):
    """Standardized top-level JSON error response envelope."""

    error: ErrorBody

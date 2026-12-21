"""Domain exceptions mapped to unified HTTP error responses in api.py."""

from typing import Any


class DomainError(Exception):
    """Base error with API code, message, details, and HTTP status."""

    status_code: int = 500
    default_code: str = "INTERNAL_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        status_code: int | None = None,
    ) -> None:
        self.code = code or self.default_code
        self.message = message
        self.details = details if details is not None else {}
        if status_code is not None:
            self.status_code = status_code
        super().__init__(message)


class NotFoundError(DomainError, LookupError):
    """Raised when a requested or referenced entity does not exist."""

    status_code = 404
    default_code = "NOT_FOUND"


class ConflictError(DomainError, RuntimeError):
    """Raised when an operation violates a business rule or state invariant."""

    status_code = 409
    default_code = "CONFLICT"

    def __init__(
        self,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code, details=details, status_code=409)

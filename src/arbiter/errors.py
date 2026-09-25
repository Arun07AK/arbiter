"""Domain errors. Services raise these; the web layer maps them to HTTP."""

from __future__ import annotations


class AppError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None, extra=None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status:
            self.status = status
        self.extra = extra or {}


class NotAuthenticated(AppError):
    status, code = 401, "not_authenticated"


class Forbidden(AppError):
    status, code = 403, "forbidden"


class NotFound(AppError):
    status, code = 404, "not_found"


class Conflict(AppError):
    status, code = 409, "conflict"


class Invalid(AppError):
    status, code = 422, "invalid"


class DeadlinePassed(AppError):
    """Deliberately a 409: the request was fine, the clock says no."""

    status, code = 409, "deadline_passed"


class RateLimited(AppError):
    status, code = 429, "rate_limited"

"""Domain errors. The API layer maps each to an HTTP status (see ``precedent.api.errors``)."""

from __future__ import annotations


class PrecedentError(Exception):
    """Base class for all expected, domain-level failures."""

    code: str = "internal_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(PrecedentError):
    code = "not_found"


class ValidationError(PrecedentError):
    code = "validation_error"


class AuthenticationError(PrecedentError):
    code = "unauthenticated"


class PermissionDeniedError(PrecedentError):
    code = "forbidden"


class RateLimitedError(PrecedentError):
    code = "rate_limited"

    def __init__(self, message: str, *, retry_after_s: int) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class ProviderError(PrecedentError):
    """An LLM or embedding provider failed.

    ``transient`` errors (timeouts, rate limits, 5xx) are worth retrying; others are not.
    """

    code = "provider_error"

    def __init__(self, message: str, *, transient: bool) -> None:
        super().__init__(message)
        self.transient = transient


class SupersededError(PrecedentError):
    """The document changed after the job was created; a newer job owns the work."""

    code = "superseded"

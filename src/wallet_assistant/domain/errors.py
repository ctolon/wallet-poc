"""Errors the domain and use cases raise. The API layer maps them to HTTP."""


class AgentburstError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message: str, **extra: object) -> None:
        super().__init__(message)
        self.message = message
        self.extra = extra


class ValidationFailed(AgentburstError):
    status, code = 422, "validation_failed"


class BadRequest(AgentburstError):
    status, code = 400, "bad_request"


class Unauthorized(AgentburstError):
    status, code = 401, "unauthorized"


class Forbidden(AgentburstError):
    status, code = 403, "forbidden"


class NotFound(AgentburstError):
    status, code = 404, "not_found"


class Conflict(AgentburstError):
    status, code = 409, "conflict"


class Expired(AgentburstError):
    status, code = 410, "expired"


class PreconditionFailed(AgentburstError):
    status, code = 412, "precondition_failed"


class PayloadTooLarge(AgentburstError):
    status, code = 413, "payload_too_large"


class RateLimited(AgentburstError):
    status, code = 429, "rate_limited"


class QuotaExceeded(RateLimited):
    code = "quota_exceeded"


class Unavailable(AgentburstError):
    status, code = 503, "unavailable"


class ActionFailed(AgentburstError):
    """The other system definitively refused an operation."""

    status, code = 422, "action_failed"


class OutcomeUnknown(AgentburstError):
    """The call may or may not have been applied, for example after a timeout."""

    status, code = 503, "outcome_unknown"


class ActionUnresolved(AgentburstError):
    """An earlier operation with the same target has no confirmed result, so this one was not sent."""

    status, code = 409, "action_unresolved"


class ArgumentsChanged(AgentburstError):
    """A step that ran again asks for something else than the first time. Nothing was sent."""

    status, code = 409, "arguments_changed"


class NeedsOperator(AgentburstError):
    """A flow stopped, because code cannot tell what is right. An operator settles it and lets it go on."""

    status, code = 409, "needs_operator"

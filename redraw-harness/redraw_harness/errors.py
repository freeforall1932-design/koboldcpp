"""Endpoint failure taxonomy shared by adapters and the scheduler.

Every failure an endpoint can produce is one of these. The scheduler retries
only the two *transient* kinds (:data:`EndpointUnavailable`,
:data:`EndpointTimeout`) and only once; protocol/rejection/cancellation
failures are deterministic and must surface immediately.
"""

from __future__ import annotations

__all__ = [
    "EndpointCancelled",
    "EndpointError",
    "EndpointProtocolError",
    "EndpointRejected",
    "EndpointTimeout",
    "EndpointUnavailable",
    "RETRYABLE_ENDPOINT_ERRORS",
]


class EndpointError(RuntimeError):
    """Base class for anything wrong while talking to an endpoint."""


class EndpointUnavailable(EndpointError):
    """Connection refused, reset, or DNS failure — the endpoint is not there."""


class EndpointTimeout(EndpointError):
    """The endpoint accepted the connection but did not answer in time."""


class EndpointRejected(EndpointError):
    """The endpoint answered with an explicit failure (HTTP 4xx/5xx or an
    error payload such as ComfyUI ``node_errors``)."""

    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


class EndpointProtocolError(EndpointError):
    """The endpoint answered, but the payload was malformed, incomplete,
    undecodable, or not the size we asked for."""


class EndpointCancelled(EndpointError):
    """Cancellation was requested (scheduler.cancel() or a timeout abort)."""


#: The only failures the scheduler may retry — everything else is deterministic.
RETRYABLE_ENDPOINT_ERRORS: tuple[type[EndpointError], ...] = (
    EndpointUnavailable,
    EndpointTimeout,
)

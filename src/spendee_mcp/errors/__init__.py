"""Domain error hierarchy.

Nothing outside ``clients/`` should ever raise or catch ``httpx`` exceptions:
the client maps transport/HTTP failures onto these types, and the MCP tool layer
maps these types onto the JSON error envelope.
"""

from __future__ import annotations

from typing import Any


class SpendeeError(Exception):
    """Base class for every error surfaced by this server.

    ``error_type`` is the stable, machine-readable discriminator returned to MCP
    clients. Keep the values snake_case and additive: agents may branch on them.
    """

    error_type: str = "spendee_error"
    default_message: str = "Unexpected Spendee integration error"

    def __init__(
        self,
        message: str | None = None,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message or self.default_message)
        self.message = message or self.default_message
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.error_type,
            "message": self.message,
            "details": self.details,
        }


class ConfigurationError(SpendeeError):
    """Server is missing or has invalid configuration (e.g. no token)."""

    error_type = "configuration_error"
    default_message = "Spendee MCP server is not configured correctly"


class CapabilityDisabledError(SpendeeError):
    """A tool was invoked while its capability flag is off."""

    error_type = "capability_disabled"
    default_message = "This capability is disabled by server configuration"


class ValidationError(SpendeeError):
    """Tool input failed validation before any network call was made."""

    error_type = "validation_error"
    default_message = "Invalid tool input"


class AuthenticationError(SpendeeError):
    error_type = "authentication_error"
    default_message = "Spendee authentication failed"


class AuthorizationError(SpendeeError):
    error_type = "authorization_error"
    default_message = "Spendee refused the request for this account"


class NotFoundError(SpendeeError):
    error_type = "not_found_error"
    default_message = "Requested Spendee resource was not found"


class RateLimitError(SpendeeError):
    error_type = "rate_limit_error"
    default_message = "Spendee rate limit exceeded"


class UpstreamError(SpendeeError):
    """Spendee answered, but with an unusable status code."""

    error_type = "upstream_error"
    default_message = "Spendee returned an unexpected response"


class TransportError(SpendeeError):
    """Network-level failure: DNS, TLS, connection reset, timeout."""

    error_type = "transport_error"
    default_message = "Could not reach the Spendee API"


class SchemaError(SpendeeError):
    """Spendee answered with a body we cannot parse or interpret.

    Expected to happen eventually: the upstream API is undocumented and may
    change shape without notice.
    """

    error_type = "schema_error"
    default_message = "Spendee returned a response in an unexpected format"


#: HTTP statuses worth retrying. Everything else is deterministic.
TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({429, 502, 503, 504})


__all__ = [
    "SpendeeError",
    "ConfigurationError",
    "CapabilityDisabledError",
    "ValidationError",
    "AuthenticationError",
    "AuthorizationError",
    "NotFoundError",
    "RateLimitError",
    "UpstreamError",
    "TransportError",
    "SchemaError",
    "TRANSIENT_STATUS_CODES",
]

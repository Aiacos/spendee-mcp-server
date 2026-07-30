"""HTTP status / transport failure -> domain error mapping."""

from __future__ import annotations

from typing import Any

from . import (
    TRANSIENT_STATUS_CODES,
    AuthenticationError,
    AuthorizationError,
    NotFoundError,
    RateLimitError,
    SpendeeError,
    UpstreamError,
)

#: Truncation limit for upstream bodies echoed back in error details. Spendee may
#: return HTML error pages; we never want those verbatim inside an MCP payload.
_MAX_DETAIL_LEN = 500


def is_transient_status(status_code: int) -> bool:
    """Return True when a request is worth retrying."""
    return status_code in TRANSIENT_STATUS_CODES


def extract_upstream_message(payload: Any) -> str | None:
    """Best-effort extraction of a human message from an unknown error body."""
    if isinstance(payload, str):
        text = payload.strip()
        return text[:_MAX_DETAIL_LEN] if text else None
    if isinstance(payload, dict):
        for key in ("message", "error", "error_description", "detail", "reason"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:_MAX_DETAIL_LEN]
            if isinstance(value, dict):
                nested = extract_upstream_message(value)
                if nested:
                    return nested
    return None


def map_http_error(
    status_code: int,
    *,
    payload: Any = None,
    method: str | None = None,
    path: str | None = None,
    request_id: str | None = None,
    retry_after: str | None = None,
) -> SpendeeError:
    """Translate a non-2xx Spendee response into a domain error.

    The returned exception always carries ``status_code`` in ``details`` so MCP
    clients can branch without parsing prose.
    """
    details: dict[str, Any] = {"status_code": status_code}
    if method:
        details["method"] = method
    if path:
        details["path"] = path
    if request_id:
        details["request_id"] = request_id

    upstream_message = extract_upstream_message(payload)
    if upstream_message:
        details["upstream_message"] = upstream_message

    if status_code == 401:
        return AuthenticationError(
            "Spendee authentication failed. Check SPENDEE_TOKEN and the configured auth header.",
            details=details,
        )
    if status_code == 403:
        return AuthorizationError(
            "Spendee rejected the request: the token is valid but not allowed to do this.",
            details=details,
        )
    if status_code == 404:
        return NotFoundError(
            "Spendee returned 404. Either the resource does not exist or the endpoint path "
            "in the internal registry is stale.",
            details=details,
        )
    if status_code == 429:
        if retry_after:
            details["retry_after"] = retry_after
        return RateLimitError(
            "Spendee rate limit exceeded. Retry later or lower request frequency.",
            details=details,
        )
    if 400 <= status_code < 500:
        return UpstreamError(
            f"Spendee rejected the request with status {status_code}.",
            details=details,
        )
    return UpstreamError(
        f"Spendee failed with status {status_code}.",
        details=details,
    )


__all__ = ["is_transient_status", "map_http_error", "extract_upstream_message"]

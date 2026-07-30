"""HTTP status / transport failure / error-envelope -> domain error mapping.

Spendee does **not** signal failures with HTTP status codes. Observed against the
live API (2026-07-30), a rejected call answers ``HTTP 200`` with::

    {"status": "ERROR", "error": {"code": 5, "message": "Not found"},
     "service": "api.unauthorized", "result": null}

So a status-only mapping would read that as success and hand back an empty list.
Both signals are therefore mapped: the status code *and* the body envelope.
"""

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


def map_body_error(
    payload: Any,
    *,
    method: str | None = None,
    path: str | None = None,
    request_id: str | None = None,
) -> SpendeeError | None:
    """Detect Spendee's in-body error envelope, returning ``None`` for a normal body.

    Deliberately conservative: it only fires when the payload carries an explicit
    ``status`` of ``ERROR``, so a legitimate record that happens to contain an
    ``error`` key is not mistaken for a failure.

    Classification prefers the ``service`` marker (``api.unauthorized``) over the
    ``message``, because the observed message on an auth failure is a misleading
    "Not found".
    """
    if not isinstance(payload, dict):
        return None
    status = payload.get("status")
    if not isinstance(status, str) or status.strip().upper() != "ERROR":
        return None

    error_block = payload.get("error")
    error_block = error_block if isinstance(error_block, dict) else {}

    service = str(payload.get("service") or "").lower()
    code = error_block.get("code")
    upstream_message = extract_upstream_message(error_block) or extract_upstream_message(payload)

    details: dict[str, Any] = {"status_code": 200, "upstream_status": "ERROR"}
    if method:
        details["method"] = method
    if path:
        details["path"] = path
    if request_id:
        details["request_id"] = request_id
    if service:
        details["upstream_service"] = service
    if code is not None:
        details["upstream_code"] = code
    if upstream_message:
        details["upstream_message"] = upstream_message

    haystack = f"{service} {upstream_message or ''}".lower()

    # Service markers are checked before message wording, and the two observed
    # auth markers get different advice because they fail at different gates:
    #   api.unauthorized -> the client-identity gate: no/unknown Api-Uuid
    #   api.forbidden    -> client identified, user credentials rejected
    if "unauthor" in service:
        return AuthenticationError(
            "Spendee did not accept the client identity (HTTP 200 with an "
            "'api.unauthorized' envelope). Set SPENDEE_DEVICE_UUID (or SPENDEE_API_UUID for a "
            "mobile session) — without a client header the API rejects every call before it "
            "even looks at the token.",
            details=details,
        )
    if "forbidden" in service or "an-authentication-exception" in service:
        return AuthenticationError(
            "Spendee accepted the client but rejected the credentials (HTTP 200 with an "
            "'api.forbidden' envelope). Check SPENDEE_TOKEN — tokens expire — and "
            "SPENDEE_AUTH_HEADER / SPENDEE_AUTH_SCHEME.",
            details=details,
        )
    if "unauthenticated" in haystack:
        return AuthenticationError(
            "Spendee rejected the credentials (HTTP 200 with an error envelope).",
            details=details,
        )
    if "permission" in haystack or "not allowed" in haystack:
        return AuthorizationError("Spendee refused the request for this account.", details=details)
    if "rate limit" in haystack or "too many" in haystack:
        return RateLimitError("Spendee rate limit exceeded.", details=details)
    if "not found" in haystack or "unknown" in haystack:
        return NotFoundError(
            "Spendee reported 'not found'. Either the resource does not exist or the "
            "endpoint path in the internal registry is stale.",
            details=details,
        )
    return UpstreamError(
        f"Spendee returned an error envelope: {upstream_message or 'no message'}.",
        details=details,
    )


__all__ = [
    "is_transient_status",
    "map_http_error",
    "map_body_error",
    "extract_upstream_message",
]

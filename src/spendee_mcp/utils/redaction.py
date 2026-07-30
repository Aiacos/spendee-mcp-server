"""Secret redaction for logs and error payloads.

Two layers of defence:

1. key-based: any mapping key that looks credential-ish is replaced wholesale;
2. pattern-based: bearer-token-like substrings inside free text are masked.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

#: Substring match, case-insensitive: covers ``authorization``, ``x-token``,
#: ``access_token``, ``refreshToken``, ``api-key``, ``set-cookie``, ...
_SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "authorization",
    "auth_header",
    "token",
    "secret",
    "password",
    "passwd",
    "cookie",
    "api_key",
    "apikey",
    "api-key",
    "credential",
    "session",
    "signature",
    # Client-identity headers: Api-Uuid gates access, so treat both as secrets.
    # Listed explicitly rather than as a bare "uuid" so record ids stay readable.
    "api_uuid",
    "api-uuid",
    "device_uuid",
    "device-uuid",
)

_BEARER_RE = re.compile(r"\b(bearer|token|basic)\s+[A-Za-z0-9._\-+/=]{8,}", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9._\-]{10,}")

_MAX_DEPTH = 6


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def redact_text(value: str) -> str:
    """Mask credential-shaped substrings inside free text."""
    value = _BEARER_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", value)
    return _JWT_RE.sub(REDACTED, value)


def redact(value: Any, _depth: int = 0) -> Any:
    """Recursively redact secrets from an arbitrary JSON-ish structure."""
    if _depth > _MAX_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        return {
            key: (REDACTED if is_sensitive_key(str(key)) else redact(item, _depth + 1))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item, _depth + 1) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def redaction_processor(_logger: Any, _method: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """structlog processor applying :func:`redact` to the whole event."""
    return redact(event_dict)  # type: ignore[return-value]


__all__ = ["redact", "redact_text", "redaction_processor", "is_sensitive_key", "REDACTED"]

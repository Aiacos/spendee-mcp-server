"""Tolerant readers for undocumented upstream payloads.

Every access to a raw Spendee field goes through here. The rules are:

* try several plausible key spellings (``id`` / ``walletId`` / ``_id`` ...);
* never raise on a missing optional field — return ``None`` and log schema drift;
* never let a single malformed record abort a whole list.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from ..logging_config import get_logger

logger = get_logger(__name__)

_MISSING = object()

#: Keys commonly used by REST/RPC hybrids to wrap the actual payload.
_ENVELOPE_KEYS: tuple[str, ...] = ("result", "data", "results", "items", "response", "payload")


def pick(
    source: Mapping[str, Any] | None,
    *keys: str,
    default: Any = None,
    context: str | None = None,
) -> Any:
    """Return the first present, non-null value among ``keys``.

    Logs a ``schema_drift`` event when nothing matches and a ``context`` label was
    supplied, so upstream changes are visible without leaking payload content.
    """
    if not isinstance(source, Mapping):
        return default
    for key in keys:
        value = source.get(key, _MISSING)
        if value is not _MISSING and value is not None:
            return value
    if context:
        logger.debug(
            "schema_drift",
            context=context,
            expected_any_of=list(keys),
            available_keys=sorted(str(k) for k in source.keys())[:25],
        )
    return default


def unwrap(payload: Any, *extra_keys: str) -> Any:
    """Strip common envelopes (``{"result": ...}``) from a response body."""
    seen = 0
    current = payload
    while isinstance(current, Mapping) and seen < 4:
        for key in (*extra_keys, *_ENVELOPE_KEYS):
            if key in current:
                current = current[key]
                seen += 1
                break
        else:
            break
    return current


def as_list(payload: Any, *extra_keys: str, context: str | None = None) -> list[Any]:
    """Coerce a response body into a list of records, whatever the envelope."""
    current = unwrap(payload, *extra_keys)
    if current is None:
        return []
    if isinstance(current, list):
        return current
    if isinstance(current, Mapping):
        # A dict-of-records keyed by id is also plausible for this API.
        values = list(current.values())
        if values and all(isinstance(v, Mapping) for v in values):
            return values
        return [current]
    if isinstance(current, Sequence) and not isinstance(current, (str, bytes)):
        return list(current)
    if context:
        logger.debug(
            "schema_drift", context=context, reason="not_a_list", type=type(current).__name__
        )
    return []


def as_mapping(payload: Any, *extra_keys: str, context: str | None = None) -> dict[str, Any]:
    """Coerce a response body into a single record mapping."""
    current = unwrap(payload, *extra_keys)
    if isinstance(current, Mapping):
        return dict(current)
    if isinstance(current, list) and current and isinstance(current[0], Mapping):
        return dict(current[0])
    if context:
        logger.debug(
            "schema_drift", context=context, reason="not_a_mapping", type=type(current).__name__
        )
    return {}


def to_str(value: Any) -> str | None:
    """Stringify ids that may arrive as int, str, or UUID."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if isinstance(value, bool):
        return None
    return str(value)


def to_decimal(value: Any) -> Decimal | None:
    """Parse a monetary amount from str/int/float without float rounding drift."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str):
        text = value.strip().replace(" ", "").replace(",", ".")
        if not text:
            return None
        try:
            return Decimal(text)
        except InvalidOperation:
            return None
    return None


def to_bool(value: Any, default: bool | None = None) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "y"}:
            return True
        if lowered in {"false", "0", "no", "n"}:
            return False
    return default


__all__ = ["pick", "unwrap", "as_list", "as_mapping", "to_str", "to_decimal", "to_bool"]

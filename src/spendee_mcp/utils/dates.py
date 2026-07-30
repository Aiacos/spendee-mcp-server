"""Date/datetime coercion.

Spendee's undocumented API has historically returned several timestamp shapes
(ISO strings with and without ``Z``, epoch seconds, epoch milliseconds), so every
inbound value goes through :func:`coerce_datetime` rather than ``fromisoformat``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from ..errors import ValidationError

#: Timestamps above this are assumed to be milliseconds (roughly year 2286 in s).
_MS_THRESHOLD = 10_000_000_000


def parse_date(value: str | date | datetime, *, field: str = "date") -> date:
    """Parse a user-supplied ``YYYY-MM-DD`` (or ISO datetime) into a ``date``.

    Raises :class:`ValidationError` — this is tool input, not upstream data.
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty ISO date string (YYYY-MM-DD)")

    text = value.strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise ValidationError(
            f"{field} is not a valid ISO date: {text!r}. Expected YYYY-MM-DD.",
            details={"field": field, "value": text},
        ) from exc


def parse_datetime(value: str | date | datetime, *, field: str = "datetime") -> datetime:
    """Parse user input into an aware UTC datetime (dates become midnight UTC)."""
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)

    text = str(value).strip()
    if not text:
        raise ValidationError(f"{field} must be a non-empty ISO datetime string")
    normalised = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        return _ensure_utc(datetime.fromisoformat(normalised))
    except ValueError:
        return datetime.combine(parse_date(text, field=field), datetime.min.time(), tzinfo=UTC)


def coerce_datetime(value: Any) -> datetime | None:
    """Best-effort parse of an *upstream* timestamp. Returns ``None`` on failure.

    Never raises: a weird timestamp must not sink an otherwise usable record.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, (int, float)):
        seconds = float(value)
        if abs(seconds) >= _MS_THRESHOLD:
            seconds /= 1000.0
        try:
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.lstrip("-").isdigit():
            return coerce_datetime(int(text))
        normalised = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            return _ensure_utc(datetime.fromisoformat(normalised))
        except ValueError:
            pass
        try:
            return datetime.combine(date.fromisoformat(text[:10]), datetime.min.time(), tzinfo=UTC)
        except ValueError:
            return None
    return None


def to_api_datetime(value: datetime) -> str:
    """Serialise to the ISO-8601 ``...Z`` form the upstream API appears to expect."""
    return _ensure_utc(value).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def to_api_date(value: date) -> str:
    return value.isoformat()


def date_range_params(
    from_date: str | date | None,
    to_date: str | date | None,
) -> tuple[date | None, date | None]:
    """Validate an optional ``[from, to]`` window, ordering included."""
    start = parse_date(from_date, field="from_date") if from_date else None
    end = parse_date(to_date, field="to_date") if to_date else None
    if start and end and start > end:
        raise ValidationError(
            "from_date must be earlier than or equal to to_date",
            details={"from_date": start.isoformat(), "to_date": end.isoformat()},
        )
    return start, end


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


__all__ = [
    "parse_date",
    "parse_datetime",
    "coerce_datetime",
    "to_api_datetime",
    "to_api_date",
    "date_range_params",
]

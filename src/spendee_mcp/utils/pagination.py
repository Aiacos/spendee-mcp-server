"""Pagination normalisation.

Upstream pagination semantics are unverified, so the server enforces its own
bounds and reports whether a page *looks* complete rather than trusting a total
count that may not exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..errors import ValidationError

DEFAULT_LIMIT = 50
MAX_LIMIT = 500


@dataclass(frozen=True)
class PageRequest:
    limit: int
    offset: int

    def as_params(self) -> dict[str, int]:
        return {"limit": self.limit, "offset": self.offset}


def normalize_pagination(
    limit: int | None = None,
    offset: int | None = None,
    *,
    default_limit: int = DEFAULT_LIMIT,
    max_limit: int = MAX_LIMIT,
) -> PageRequest:
    """Clamp and validate pagination input coming from a tool call."""
    effective_limit = default_limit if limit is None else limit
    effective_offset = 0 if offset is None else offset

    if not isinstance(effective_limit, int) or isinstance(effective_limit, bool):
        raise ValidationError("limit must be an integer")
    if not isinstance(effective_offset, int) or isinstance(effective_offset, bool):
        raise ValidationError("offset must be an integer")
    if effective_limit < 1:
        raise ValidationError("limit must be >= 1", details={"limit": effective_limit})
    if effective_offset < 0:
        raise ValidationError("offset must be >= 0", details={"offset": effective_offset})

    return PageRequest(limit=min(effective_limit, max_limit), offset=effective_offset)


def page_meta(page: PageRequest, returned: int) -> dict[str, Any]:
    """Pagination block for the tool ``meta`` object.

    ``has_more`` is a heuristic: a full page suggests more rows exist. It is
    intentionally conservative because no reliable total is available upstream.
    """
    return {
        "limit": page.limit,
        "offset": page.offset,
        "returned": returned,
        "has_more": returned >= page.limit,
        "next_offset": page.offset + returned if returned >= page.limit else None,
    }


__all__ = ["PageRequest", "normalize_pagination", "page_meta", "DEFAULT_LIMIT", "MAX_LIMIT"]

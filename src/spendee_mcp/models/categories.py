"""Category models."""

from __future__ import annotations

from typing import Literal

from .common import BaseSpendeeModel

CategoryKind = Literal["expense", "income", "unknown"]


class Category(BaseSpendeeModel):
    """A transaction category, optionally scoped to a wallet."""

    id: str
    name: str | None = None
    kind: CategoryKind = "unknown"
    wallet_id: str | None = None
    parent_id: str | None = None
    color: str | None = None
    image: str | None = None
    is_default: bool | None = None


__all__ = ["Category", "CategoryKind"]

"""Wallet models."""

from __future__ import annotations

from datetime import datetime

from .common import BaseSpendeeModel, Money


class Wallet(BaseSpendeeModel):
    """A Spendee wallet (account).

    Only ``id`` is guaranteed; everything else is optional because the upstream
    payload varies by wallet kind (manual, bank-linked, shared).
    """

    id: str
    name: str | None = None
    currency: str | None = None
    balance: Money | None = None
    starting_balance: Money | None = None
    type: str | None = None
    is_shared: bool | None = None
    is_bank: bool | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


__all__ = ["Wallet"]

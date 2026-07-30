"""Transaction models: normalised records plus validated write requests."""

from __future__ import annotations

from datetime import date as date_type
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .common import BaseSpendeeModel, Money

TransactionType = Literal["expense", "income"]


class Transaction(BaseSpendeeModel):
    """A normalised transaction.

    ``amount`` keeps the upstream sign (negative = expense); ``type`` exposes the
    same information in a form an agent can filter on without sign arithmetic.
    """

    id: str
    wallet_id: str | None = None
    amount: Money | None = None
    currency: str | None = None
    type: TransactionType | None = None
    date: datetime | None = None
    category_id: str | None = None
    category_name: str | None = None
    note: str | None = None
    is_pending: bool | None = None
    is_transfer: bool | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class TransactionListQuery(BaseSpendeeModel):
    """Validated input for ``spendee_list_transactions``."""

    wallet_id: str = Field(min_length=1)
    from_date: date_type | None = None
    to_date: date_type | None = None
    category_id: str | None = None
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check_range(self) -> TransactionListQuery:
        if self.from_date and self.to_date and self.from_date > self.to_date:
            raise ValueError("from_date must be earlier than or equal to to_date")
        return self


class TransactionCreateRequest(BaseSpendeeModel):
    """Validated input for ``spendee_create_transaction``.

    ``amount`` is always a positive magnitude; the expense/income sign is derived
    from ``type`` so an agent cannot accidentally book an income as an expense by
    passing the wrong sign.
    """

    wallet_id: str = Field(min_length=1)
    amount: Decimal = Field(gt=0)
    type: TransactionType
    date: date_type
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    category_id: str | None = None
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        code = value.strip().upper()
        if not code.isalpha():
            raise ValueError("currency must be a 3-letter ISO 4217 code, e.g. EUR")
        return code

    @property
    def signed_amount(self) -> Decimal:
        return -abs(self.amount) if self.type == "expense" else abs(self.amount)


class TransactionUpdateRequest(BaseSpendeeModel):
    """Validated partial update. At least one mutable field must be supplied."""

    transaction_id: str = Field(min_length=1)
    wallet_id: str = Field(min_length=1)
    amount: Decimal | None = Field(default=None, gt=0)
    type: TransactionType | None = None
    date: date_type | None = None
    category_id: str | None = None
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _require_a_change(self) -> TransactionUpdateRequest:
        mutable = (self.amount, self.type, self.date, self.category_id, self.note)
        if all(value is None for value in mutable):
            raise ValueError("provide at least one of: amount, type, date, category_id, note")
        if self.amount is not None and self.type is None:
            raise ValueError("type is required when amount is updated, to determine the sign")
        return self

    @property
    def signed_amount(self) -> Decimal | None:
        if self.amount is None:
            return None
        return -abs(self.amount) if self.type == "expense" else abs(self.amount)


__all__ = [
    "Transaction",
    "TransactionType",
    "TransactionListQuery",
    "TransactionCreateRequest",
    "TransactionUpdateRequest",
]

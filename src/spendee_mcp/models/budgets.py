"""Budget models."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator, model_validator

from .common import BaseSpendeeModel, Money

BudgetPeriod = Literal["weekly", "monthly", "yearly", "custom", "unknown"]

#: Accepted period aliases -> canonical value. Upstream has used both singular
#: nouns ("month") and adjectives ("monthly") over time.
_PERIOD_ALIASES: dict[str, str] = {
    "week": "weekly",
    "weekly": "weekly",
    "month": "monthly",
    "monthly": "monthly",
    "year": "yearly",
    "yearly": "yearly",
    "annual": "yearly",
    "custom": "custom",
}


def canonical_period(value: str | None) -> BudgetPeriod:
    if not value:
        return "unknown"
    return _PERIOD_ALIASES.get(str(value).strip().lower(), "unknown")  # type: ignore[return-value]


class Budget(BaseSpendeeModel):
    """A normalised budget record."""

    id: str
    name: str | None = None
    amount: Money | None = None
    spent: Money | None = None
    currency: str | None = None
    period: BudgetPeriod = "unknown"
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    wallet_ids: list[str] = []
    category_ids: list[str] = []
    created_at: datetime | None = None
    updated_at: datetime | None = None


class BudgetCreateRequest(BaseSpendeeModel):
    """Validated input for ``spendee_create_budget``."""

    name: str = Field(min_length=1, max_length=200)
    amount: Decimal = Field(gt=0)
    period: Literal["weekly", "monthly", "yearly", "custom"] = "monthly"
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    wallet_ids: list[str] = Field(default_factory=list)
    category_ids: list[str] = Field(default_factory=list)
    starts_at: date | None = None
    ends_at: date | None = None

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        code = value.strip().upper()
        if not code.isalpha():
            raise ValueError("currency must be a 3-letter ISO 4217 code, e.g. EUR")
        return code

    @model_validator(mode="after")
    def _check_window(self) -> BudgetCreateRequest:
        if self.period == "custom" and not (self.starts_at and self.ends_at):
            raise ValueError("starts_at and ends_at are required when period is 'custom'")
        if self.starts_at and self.ends_at and self.starts_at > self.ends_at:
            raise ValueError("starts_at must be earlier than or equal to ends_at")
        return self


class BudgetUpdateRequest(BaseSpendeeModel):
    """Validated partial budget update."""

    budget_id: str = Field(min_length=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    amount: Decimal | None = Field(default=None, gt=0)
    period: Literal["weekly", "monthly", "yearly", "custom"] | None = None
    wallet_ids: list[str] | None = None
    category_ids: list[str] | None = None
    starts_at: date | None = None
    ends_at: date | None = None

    @model_validator(mode="after")
    def _require_a_change(self) -> BudgetUpdateRequest:
        mutable = (
            self.name,
            self.amount,
            self.period,
            self.wallet_ids,
            self.category_ids,
            self.starts_at,
            self.ends_at,
        )
        if all(value is None for value in mutable):
            raise ValueError(
                "provide at least one of: name, amount, period, wallet_ids, "
                "category_ids, starts_at, ends_at"
            )
        if self.starts_at and self.ends_at and self.starts_at > self.ends_at:
            raise ValueError("starts_at must be earlier than or equal to ends_at")
        return self


__all__ = [
    "Budget",
    "BudgetPeriod",
    "BudgetCreateRequest",
    "BudgetUpdateRequest",
    "canonical_period",
]

"""Budget domain logic."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from ..clients.spendee_client import SpendeeClient
from ..errors import NotFoundError
from ..logging_config import get_logger
from ..models.budgets import (
    Budget,
    BudgetCreateRequest,
    BudgetUpdateRequest,
    canonical_period,
)
from ..utils.dates import coerce_datetime, to_api_date
from ..utils.normalize import as_list, as_mapping, pick, to_decimal, to_str

logger = get_logger(__name__)


def _id_list(value: Any) -> list[str]:
    """Accept ``["id"]``, ``[{"id": ...}]`` or a bare id, return a list of ids."""
    if value is None:
        return []
    if isinstance(value, (str, int)):
        single = to_str(value)
        return [single] if single else []
    if isinstance(value, Mapping):
        single = to_str(pick(value, "id", "_id"))
        return [single] if single else []
    if isinstance(value, (list, tuple)):
        ids: list[str] = []
        for item in value:
            if isinstance(item, Mapping):
                candidate = to_str(pick(item, "id", "_id", "walletId", "categoryId"))
            else:
                candidate = to_str(item)
            if candidate:
                ids.append(candidate)
        return ids
    return []


def normalize_budget(raw: Mapping[str, Any]) -> Budget | None:
    budget_id = to_str(pick(raw, "id", "budgetId", "budget_id", "_id", "uuid", context="budget.id"))
    if not budget_id:
        return None

    return Budget(
        id=budget_id,
        name=to_str(pick(raw, "name", "title")),
        amount=to_decimal(pick(raw, "amount", "limit", "value", "budgetAmount")),
        spent=to_decimal(pick(raw, "spent", "used", "currentAmount", "spentAmount")),
        currency=to_str(pick(raw, "currency", "currencyCode")),
        period=canonical_period(to_str(pick(raw, "period", "interval", "periodType"))),
        starts_at=coerce_datetime(pick(raw, "startDate", "starts_at", "startsAt", "from")),
        ends_at=coerce_datetime(pick(raw, "endDate", "ends_at", "endsAt", "to")),
        wallet_ids=_id_list(pick(raw, "walletIds", "wallet_ids", "wallets", "walletId")),
        category_ids=_id_list(pick(raw, "categoryIds", "category_ids", "categories", "categoryId")),
        created_at=coerce_datetime(pick(raw, "createdAt", "created_at")),
        updated_at=coerce_datetime(pick(raw, "updatedAt", "updated_at")),
    )


class BudgetService:
    def __init__(self, client: SpendeeClient) -> None:
        self.client = client

    async def list_budgets(self, wallet_id: str | None = None) -> list[Budget]:
        payload = await self.client.list_budgets()
        records = as_list(payload, "budgets", context="budget_list")

        budgets: list[Budget] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            budget = normalize_budget(record)
            if budget is None:
                continue
            # No wallet filter is known upstream, so scope client-side.
            if wallet_id and budget.wallet_ids and wallet_id not in budget.wallet_ids:
                continue
            budgets.append(budget)
        return budgets

    async def get_budget(self, budget_id: str) -> Budget:
        for budget in await self.list_budgets():
            if budget.id == budget_id:
                return budget
        raise NotFoundError(
            f"No budget with id {budget_id!r} was found.", details={"budget_id": budget_id}
        )

    async def create_budget(self, request: BudgetCreateRequest) -> Budget:
        payload = await self.client.create_budget(
            name=request.name,
            amount=float(request.amount),
            period=request.period,
            currency=request.currency,
            wallet_ids=request.wallet_ids or None,
            category_ids=request.category_ids or None,
            starts_at=_as_api_date(request.starts_at),
            ends_at=_as_api_date(request.ends_at),
        )
        record = as_mapping(payload, "budget", context="budget_create")
        created = normalize_budget(record) if record else None
        if created is not None:
            return created

        logger.info("budget_create_thin_response", name=request.name)
        return Budget(
            id=to_str(pick(record, "id", "budgetId", "_id")) or "unknown",
            name=request.name,
            amount=request.amount,
            currency=request.currency,
            period=request.period,
            starts_at=coerce_datetime(request.starts_at),
            ends_at=coerce_datetime(request.ends_at),
            wallet_ids=request.wallet_ids,
            category_ids=request.category_ids,
        )

    async def update_budget(self, request: BudgetUpdateRequest) -> Budget:
        payload = await self.client.update_budget(
            budget_id=request.budget_id,
            name=request.name,
            amount=float(request.amount) if request.amount is not None else None,
            period=request.period,
            wallet_ids=request.wallet_ids,
            category_ids=request.category_ids,
            starts_at=_as_api_date(request.starts_at),
            ends_at=_as_api_date(request.ends_at),
        )
        record = as_mapping(payload, "budget", context="budget_update")
        updated = normalize_budget(record) if record else None
        if updated is not None:
            return updated

        logger.info("budget_update_thin_response", budget_id=request.budget_id)
        return await self.get_budget(request.budget_id)

    async def delete_budget(self, budget_id: str) -> dict[str, Any]:
        await self.client.delete_budget(budget_id)
        return {"id": budget_id, "deleted": True}


def _as_api_date(value: date | None) -> str | None:
    return to_api_date(value) if value else None


__all__ = ["BudgetService", "normalize_budget"]

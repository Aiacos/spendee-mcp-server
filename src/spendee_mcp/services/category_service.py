"""Category domain logic."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..clients.spendee_client import SpendeeClient
from ..errors import NotFoundError
from ..logging_config import get_logger
from ..models.categories import Category
from ..utils.normalize import as_list, pick, to_bool, to_str

logger = get_logger(__name__)

_EXPENSE_HINTS = {"expense", "expenses", "spending", "outcome", "-1", "0"}
_INCOME_HINTS = {"income", "incomes", "earning", "revenue", "1"}


def _classify(raw: Mapping[str, Any]) -> str:
    """Infer expense/income from whichever hint the payload happens to carry."""
    marker = pick(raw, "type", "categoryType", "kind", "nature", "transactionType")
    if marker is not None:
        text = str(marker).strip().lower()
        if text in _EXPENSE_HINTS:
            return "expense"
        if text in _INCOME_HINTS:
            return "income"

    is_income = to_bool(pick(raw, "isIncome", "is_income", "income"))
    if is_income is True:
        return "income"
    if is_income is False:
        return "expense"
    return "unknown"


def normalize_category(raw: Mapping[str, Any], *, wallet_id: str | None = None) -> Category | None:
    category_id = to_str(
        pick(raw, "id", "categoryId", "category_id", "_id", "uuid", context="category.id")
    )
    if not category_id:
        return None

    return Category(
        id=category_id,
        name=to_str(pick(raw, "name", "title", "categoryName")),
        kind=_classify(raw),  # type: ignore[arg-type]
        wallet_id=to_str(pick(raw, "walletId", "wallet_id")) or wallet_id,
        parent_id=to_str(pick(raw, "parentId", "parent_id", "parentCategoryId")),
        color=to_str(pick(raw, "color", "colour", "hexColor")),
        image=to_str(pick(raw, "image", "icon", "imageUrl")),
        is_default=to_bool(pick(raw, "isDefault", "is_default", "default")),
    )


class CategoryService:
    def __init__(self, client: SpendeeClient) -> None:
        self.client = client

    async def list_categories(
        self,
        wallet_id: str | None = None,
        *,
        kind: str | None = None,
    ) -> list[Category]:
        payload = await self.client.list_categories(wallet_id)
        records = as_list(payload, "categories", context="category_list")

        categories: list[Category] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            category = normalize_category(record, wallet_id=wallet_id)
            if category is None:
                continue
            if kind and kind != "any" and category.kind != kind:
                continue
            categories.append(category)
        return categories

    async def get_category(self, category_id: str, wallet_id: str | None = None) -> Category:
        """Resolve one category.

        No single-category endpoint is known upstream, so this filters the list.
        """
        for category in await self.list_categories(wallet_id):
            if category.id == category_id:
                return category
        raise NotFoundError(
            f"No category with id {category_id!r} was found"
            + (f" in wallet {wallet_id!r}." if wallet_id else "."),
            details={"category_id": category_id, "wallet_id": wallet_id},
        )


__all__ = ["CategoryService", "normalize_category"]

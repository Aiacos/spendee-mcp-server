"""Stable, server-owned data models.

These deliberately do **not** mirror Spendee's raw payloads: the services layer
normalises upstream records into these shapes so that an upstream field rename
cannot change the contract seen by MCP clients.
"""

from .budgets import Budget, BudgetCreateRequest, BudgetUpdateRequest
from .categories import Category
from .common import ResponseMeta, error_response, ok_response
from .transactions import (
    Transaction,
    TransactionCreateRequest,
    TransactionListQuery,
    TransactionType,
    TransactionUpdateRequest,
)
from .wallets import Wallet

__all__ = [
    "Budget",
    "BudgetCreateRequest",
    "BudgetUpdateRequest",
    "Category",
    "ResponseMeta",
    "Transaction",
    "TransactionCreateRequest",
    "TransactionListQuery",
    "TransactionType",
    "TransactionUpdateRequest",
    "Wallet",
    "error_response",
    "ok_response",
]

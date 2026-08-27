"""Transaction domain logic."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from ..clients.spendee_client import SpendeeClient
from ..errors import NotFoundError, SchemaError
from ..logging_config import get_logger
from ..models.transactions import (
    Transaction,
    TransactionCreateRequest,
    TransactionListQuery,
    TransactionUpdateRequest,
)
from ..utils.dates import coerce_datetime, to_api_datetime
from ..utils.normalize import as_list, as_mapping, pick, to_bool, to_decimal, to_str

logger = get_logger(__name__)

#: Page size used against the upstream when the whole set must be fetched.
_UPSTREAM_PAGE_SIZE = 500
#: Safety cap on how many records one tool call will pull before filtering.
_FETCH_CAP = 2000


def _infer_type(raw: Mapping[str, Any], amount: Decimal | None) -> str | None:
    """Prefer an explicit upstream marker, fall back to the sign of the amount."""
    marker = pick(raw, "type", "transactionType", "kind")
    if marker is not None:
        text = str(marker).strip().lower()
        if text in {"expense", "outcome", "spending"}:
            return "expense"
        if text in {"income", "earning", "revenue"}:
            return "income"
    if amount is None:
        return None
    return "expense" if amount < 0 else "income"


def _made_at(value: date) -> str:
    """Serialise a calendar date as the midnight-UTC timestamp the API expects."""
    return to_api_datetime(datetime(value.year, value.month, value.day, tzinfo=UTC))


def _category_fields(raw: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Category can arrive as a flat id, a nested object, or both."""
    category = pick(raw, "category", "categoryData")
    if isinstance(category, Mapping):
        return (
            to_str(pick(category, "id", "categoryId", "_id")),
            to_str(pick(category, "name", "title")),
        )
    return (
        to_str(pick(raw, "categoryId", "category_id", "category")),
        to_str(pick(raw, "categoryName", "category_name")),
    )


def normalize_transaction(
    raw: Mapping[str, Any], *, wallet_id: str | None = None
) -> Transaction | None:
    transaction_id = to_str(
        pick(raw, "id", "transactionId", "transaction_id", "_id", "uuid", context="transaction.id")
    )
    if not transaction_id:
        return None

    amount = to_decimal(pick(raw, "amount", "value", "sum"))
    category_id, category_name = _category_fields(raw)

    return Transaction(
        id=transaction_id,
        wallet_id=to_str(pick(raw, "walletId", "wallet_id")) or wallet_id,
        amount=amount,
        currency=to_str(pick(raw, "currency", "currencyCode", "currency_code")),
        type=_infer_type(raw, amount),  # type: ignore[arg-type]
        # `start_date` is what the live API actually returns (verified 2026-07-30);
        # the camelCase spellings are kept as fallbacks in case the shape drifts.
        date=coerce_datetime(
            pick(raw, "start_date", "madeAt", "made_at", "date", "startDate", "occurredAt")
        ),
        category_id=category_id,
        category_name=category_name,
        note=to_str(pick(raw, "note", "notes", "description", "memo")),
        is_pending=to_bool(pick(raw, "isPending", "is_pending", "pending")),
        is_transfer=to_bool(pick(raw, "isTransfer", "is_transfer", "transfer")),
        created_at=coerce_datetime(pick(raw, "created", "createdAt", "created_at")),
        updated_at=coerce_datetime(pick(raw, "modified", "updatedAt", "updated_at")),
    )


class TransactionService:
    def __init__(self, client: SpendeeClient) -> None:
        self.client = client

    async def list_transactions(self, query: TransactionListQuery) -> list[Transaction]:
        # Verified live (2026-08-27): the upstream ignores `start_date`,
        # `end_date` AND `category_id` outright, and returns records in no
        # useful order — only `limit`/`offset` have any effect. Every filter,
        # the ordering and the pagination therefore happen HERE, over the whole
        # set, because slicing an arbitrarily-ordered page upstream and then
        # filtering it would silently drop matching records. The filter fields
        # are still sent, so nothing breaks if a future deployment honours them.
        records = await self._fetch_all_records(query)

        transactions: list[Transaction] = []
        skipped = 0
        for record in records:
            if not isinstance(record, Mapping):
                skipped += 1
                continue
            transaction = normalize_transaction(record, wallet_id=query.wallet_id)
            if transaction is None:
                skipped += 1
                continue
            transactions.append(transaction)

        if skipped:
            logger.warning("transactions_skipped", count=skipped, reason="unusable_record")
        if not transactions and records:
            raise SchemaError(
                "Spendee returned transaction records this server could not interpret.",
                details={"records": len(records), "wallet_id": query.wallet_id},
            )

        if query.category_id:
            transactions = [t for t in transactions if t.category_id == query.category_id]

        if query.from_date or query.to_date:
            dateless = sum(1 for t in transactions if t.date is None)
            if dateless:
                # A record whose date cannot be read cannot be proven to match
                # the requested range; excluding it is the lesser surprise.
                logger.warning("transactions_dateless_excluded", count=dateless)
            transactions = [
                t
                for t in transactions
                if t.date is not None
                and (query.from_date is None or t.date.date() >= query.from_date)
                and (query.to_date is None or t.date.date() <= query.to_date)
            ]

        # Sort newest-first; records with no usable date sink to the end rather
        # than being dropped, since a dateless record is still real data.
        transactions.sort(key=lambda t: (t.date is not None, t.date), reverse=True)
        return transactions[query.offset : query.offset + query.limit]

    async def _fetch_all_records(self, query: TransactionListQuery) -> list[Any]:
        """Page through the wallet's transactions up to :data:`_FETCH_CAP`."""
        records: list[Any] = []
        offset = 0
        while len(records) < _FETCH_CAP:
            payload = await self.client.list_transactions(
                wallet_id=query.wallet_id,
                from_date=query.from_date,
                to_date=query.to_date,
                category_id=query.category_id,
                limit=_UPSTREAM_PAGE_SIZE,
                offset=offset,
            )
            page = as_list(payload, "transactions", context="transaction_list")
            records.extend(page)
            if len(page) < _UPSTREAM_PAGE_SIZE:
                return records
            offset += _UPSTREAM_PAGE_SIZE
        logger.warning(
            "transactions_fetch_capped",
            cap=_FETCH_CAP,
            wallet_id=query.wallet_id,
            hint="older records beyond the cap are not considered by filters",
        )
        return records

    async def get_transaction(
        self, transaction_id: str, wallet_id: str | None = None
    ) -> Transaction:
        payload = await self.client.get_transaction(transaction_id, wallet_id)
        record = as_mapping(payload, "transaction", context="transaction_get")
        transaction = normalize_transaction(record, wallet_id=wallet_id) if record else None
        if transaction is None:
            raise NotFoundError(
                f"No transaction with id {transaction_id!r} was found.",
                details={"transaction_id": transaction_id, "wallet_id": wallet_id},
            )
        return transaction

    async def create_transaction(self, request: TransactionCreateRequest) -> Transaction:
        """Create a transaction.

        The sign is derived from ``request.type`` — expenses are sent negative —
        so an agent cannot book an income by passing a positive expense amount.
        """
        payload = await self.client.create_transaction(
            wallet_id=request.wallet_id,
            amount=float(request.signed_amount),
            made_at=_made_at(request.date),
            currency=request.currency,
            category_id=request.category_id,
            note=request.note,
        )
        record = as_mapping(payload, "transaction", context="transaction_create")
        created = normalize_transaction(record, wallet_id=request.wallet_id) if record else None
        if created is not None:
            return created

        # Some RPC endpoints answer with just an id or an empty ack. Echo back a
        # best-effort representation rather than failing a write that succeeded.
        logger.info("transaction_create_thin_response", wallet_id=request.wallet_id)
        echoed_id = to_str(pick(record, "id", "transactionId", "_id")) or "unknown"
        return Transaction(
            id=echoed_id,
            wallet_id=request.wallet_id,
            amount=request.signed_amount,
            currency=request.currency,
            type=request.type,
            date=coerce_datetime(request.date),
            category_id=request.category_id,
            note=request.note,
        )

    async def update_transaction(self, request: TransactionUpdateRequest) -> Transaction:
        signed = request.signed_amount
        payload = await self.client.update_transaction(
            transaction_id=request.transaction_id,
            wallet_id=request.wallet_id,
            amount=float(signed) if signed is not None else None,
            made_at=_made_at(request.date) if request.date else None,
            category_id=request.category_id,
            note=request.note,
        )
        record = as_mapping(payload, "transaction", context="transaction_update")
        updated = normalize_transaction(record, wallet_id=request.wallet_id) if record else None
        if updated is not None:
            return updated

        # Thin ack: re-read so the caller always gets the persisted state.
        logger.info("transaction_update_thin_response", transaction_id=request.transaction_id)
        return await self.get_transaction(request.transaction_id, request.wallet_id)

    async def delete_transaction(self, transaction_id: str, wallet_id: str) -> dict[str, Any]:
        await self.client.delete_transaction(transaction_id=transaction_id, wallet_id=wallet_id)
        return {"id": transaction_id, "wallet_id": wallet_id, "deleted": True}


__all__ = ["TransactionService", "normalize_transaction"]

"""Transaction MCP tools.

Write and delete tools are only registered when the matching capability flag is
enabled, so an agent connected to a read-only server cannot even see them.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from pydantic import Field

from ..config import CAP_TRANSACTIONS_DELETE, CAP_TRANSACTIONS_READ, CAP_TRANSACTIONS_WRITE
from ..errors import ValidationError
from ..models.common import ok_response
from ..models.transactions import (
    TransactionCreateRequest,
    TransactionListQuery,
    TransactionUpdateRequest,
)
from ..utils.pagination import normalize_pagination, page_meta
from . import ToolContext, tool_handler


def register_transaction_tools(mcp: FastMCP, ctx: ToolContext) -> list[str]:
    """Register transaction tools honouring the capability flags."""
    registered: list[str] = []

    @mcp.tool(name="spendee_list_transactions", tags={"spendee", "transactions", "read"})
    @tool_handler
    async def spendee_list_transactions(
        wallet_id: Annotated[
            str, Field(description="Wallet id to read transactions from (required).")
        ],
        from_date: Annotated[
            str | None, Field(description="Inclusive start date, ISO format YYYY-MM-DD.")
        ] = None,
        to_date: Annotated[
            str | None, Field(description="Inclusive end date, ISO format YYYY-MM-DD.")
        ] = None,
        category_id: Annotated[
            str | None, Field(description="Optional category id filter.")
        ] = None,
        limit: Annotated[
            int, Field(description="Max transactions to return (1-500).", ge=1, le=500)
        ] = 50,
        offset: Annotated[int, Field(description="Rows to skip, for paging.", ge=0)] = 0,
    ) -> dict[str, Any]:
        """List transactions in a wallet, optionally filtered by date range and category.

        Amounts keep Spendee's sign convention: negative is an expense, positive
        is income. `meta.pagination.has_more` is a hint based on page fullness —
        the upstream API provides no reliable total count.
        """
        ctx.require_token()
        ctx.require_capability(CAP_TRANSACTIONS_READ)
        page = normalize_pagination(limit, offset)
        query = TransactionListQuery(
            wallet_id=wallet_id,
            from_date=from_date,  # type: ignore[arg-type]
            to_date=to_date,  # type: ignore[arg-type]
            category_id=category_id,
            limit=page.limit,
            offset=page.offset,
        )
        transactions = await ctx.transactions.list_transactions(query)
        return ok_response(
            [transaction.to_json_dict() for transaction in transactions],
            capabilities=ctx.capabilities(),
            wallet_id=wallet_id,
            pagination=page_meta(page, len(transactions)),
        )

    registered.append("spendee_list_transactions")

    @mcp.tool(name="spendee_get_transaction", tags={"spendee", "transactions", "read"})
    @tool_handler
    async def spendee_get_transaction(
        transaction_id: Annotated[str, Field(description="Transaction id to fetch.")],
        wallet_id: Annotated[
            str | None,
            Field(description="Wallet id owning the transaction. Recommended when known."),
        ] = None,
    ) -> dict[str, Any]:
        """Get a single transaction by id, including amount, date, category and note."""
        ctx.require_token()
        ctx.require_capability(CAP_TRANSACTIONS_READ)
        transaction = await ctx.transactions.get_transaction(transaction_id, wallet_id)
        return ok_response(transaction.to_json_dict(), capabilities=ctx.capabilities(), count=1)

    registered.append("spendee_get_transaction")

    if ctx.settings.enable_write_tools:

        @mcp.tool(name="spendee_create_transaction", tags={"spendee", "transactions", "write"})
        @tool_handler
        async def spendee_create_transaction(
            wallet_id: Annotated[str, Field(description="Wallet id to book the transaction in.")],
            amount: Annotated[
                float,
                Field(
                    description=(
                        "Positive magnitude of the transaction. Do NOT pass a negative "
                        "number for expenses: the sign is derived from `type`."
                    ),
                    gt=0,
                ),
            ],
            type: Annotated[
                Literal["expense", "income"],
                Field(description="'expense' books money out, 'income' books money in."),
            ],
            date: Annotated[str, Field(description="Transaction date, ISO format YYYY-MM-DD.")],
            currency: Annotated[
                str | None,
                Field(description="ISO 4217 code, e.g. EUR. Defaults to the wallet currency."),
            ] = None,
            category_id: Annotated[
                str | None, Field(description="Category id from spendee_list_categories.")
            ] = None,
            note: Annotated[
                str | None, Field(description="Free-text note.", max_length=1000)
            ] = None,
        ) -> dict[str, Any]:
            """Create a new expense or income transaction in a Spendee wallet.

            This writes real financial data to the user's account. Confirm the
            wallet, amount and date with the user before calling it.
            """
            ctx.require_token()
            ctx.require_capability(CAP_TRANSACTIONS_WRITE)
            request = TransactionCreateRequest(
                wallet_id=wallet_id,
                amount=amount,  # type: ignore[arg-type]
                type=type,
                date=date,  # type: ignore[arg-type]
                currency=currency,
                category_id=category_id,
                note=note,
            )
            created = await ctx.transactions.create_transaction(request)
            return ok_response(
                created.to_json_dict(), capabilities=ctx.capabilities(), count=1, action="created"
            )

        registered.append("spendee_create_transaction")

        @mcp.tool(name="spendee_update_transaction", tags={"spendee", "transactions", "write"})
        @tool_handler
        async def spendee_update_transaction(
            transaction_id: Annotated[str, Field(description="Transaction id to update.")],
            wallet_id: Annotated[str, Field(description="Wallet id owning the transaction.")],
            amount: Annotated[
                float | None,
                Field(description="New positive magnitude. Requires `type` to set the sign.", gt=0),
            ] = None,
            type: Annotated[
                Literal["expense", "income"] | None,
                Field(description="Required when `amount` changes."),
            ] = None,
            date: Annotated[str | None, Field(description="New date, YYYY-MM-DD.")] = None,
            category_id: Annotated[str | None, Field(description="New category id.")] = None,
            note: Annotated[str | None, Field(description="New note.", max_length=1000)] = None,
        ) -> dict[str, Any]:
            """Partially update an existing transaction. Only the fields you pass change.

            At least one mutable field is required. If the upstream endpoint
            returns a bare acknowledgement, the transaction is re-read so the
            response always reflects persisted state.
            """
            ctx.require_token()
            ctx.require_capability(CAP_TRANSACTIONS_WRITE)
            request = TransactionUpdateRequest(
                transaction_id=transaction_id,
                wallet_id=wallet_id,
                amount=amount,  # type: ignore[arg-type]
                type=type,
                date=date,  # type: ignore[arg-type]
                category_id=category_id,
                note=note,
            )
            updated = await ctx.transactions.update_transaction(request)
            return ok_response(
                updated.to_json_dict(), capabilities=ctx.capabilities(), count=1, action="updated"
            )

        registered.append("spendee_update_transaction")

    if ctx.settings.enable_delete_tools:

        @mcp.tool(name="spendee_delete_transaction", tags={"spendee", "transactions", "delete"})
        @tool_handler
        async def spendee_delete_transaction(
            transaction_id: Annotated[str, Field(description="Transaction id to delete.")],
            wallet_id: Annotated[str, Field(description="Wallet id owning the transaction.")],
            confirm: Annotated[
                bool,
                Field(description="Must be true. Guard against accidental deletion."),
            ] = False,
        ) -> dict[str, Any]:
            """Permanently delete a transaction. Irreversible — ask the user first.

            Requires `confirm=true`; without it the call is rejected before any
            request reaches Spendee.
            """
            ctx.require_token()
            ctx.require_capability(CAP_TRANSACTIONS_DELETE)
            if not confirm:
                raise ValidationError(
                    "Deletion requires confirm=true. Ask the user to confirm before retrying.",
                    details={"transaction_id": transaction_id},
                )
            result = await ctx.transactions.delete_transaction(transaction_id, wallet_id)
            return ok_response(result, capabilities=ctx.capabilities(), count=1, action="deleted")

        registered.append("spendee_delete_transaction")

    return registered


__all__ = ["register_transaction_tools"]

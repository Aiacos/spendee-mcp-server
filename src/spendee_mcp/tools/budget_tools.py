"""Budget MCP tools.

The whole group is gated behind ``SPENDEE_ENABLE_BUDGET_TOOLS``; writes and
deletes additionally require the write/delete flags.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from pydantic import Field

from ..config import CAP_BUDGETS_DELETE, CAP_BUDGETS_READ, CAP_BUDGETS_WRITE
from ..errors import ValidationError
from ..models.budgets import BudgetCreateRequest, BudgetUpdateRequest
from ..models.common import ok_response
from . import ToolContext, tool_handler


def register_budget_tools(mcp: FastMCP, ctx: ToolContext) -> list[str]:
    """Register budget tools; returns the names registered (empty when disabled)."""
    if not ctx.settings.enable_budget_tools:
        return []

    registered: list[str] = []

    @mcp.tool(name="spendee_list_budgets", tags={"spendee", "budgets", "read"})
    @tool_handler
    async def spendee_list_budgets(
        wallet_id: Annotated[
            str | None,
            Field(description="Optional wallet id; keeps only budgets scoped to that wallet."),
        ] = None,
    ) -> dict[str, Any]:
        """List budgets with their amount, period and (when available) spent total.

        Wallet filtering is applied by this server, since the upstream endpoint
        takes no wallet parameter.
        """
        ctx.require_token()
        ctx.require_capability(CAP_BUDGETS_READ)
        budgets = await ctx.budgets.list_budgets(wallet_id)
        return ok_response(
            [budget.to_json_dict() for budget in budgets],
            capabilities=ctx.capabilities(),
            wallet_id=wallet_id,
        )

    registered.append("spendee_list_budgets")

    if ctx.settings.enable_write_tools:

        @mcp.tool(name="spendee_create_budget", tags={"spendee", "budgets", "write"})
        @tool_handler
        async def spendee_create_budget(
            name: Annotated[str, Field(description="Human-readable budget name.")],
            amount: Annotated[float, Field(description="Budget limit, positive.", gt=0)],
            period: Annotated[
                Literal["weekly", "monthly", "yearly", "custom"],
                Field(description="Budget period. 'custom' requires starts_at and ends_at."),
            ] = "monthly",
            currency: Annotated[str | None, Field(description="ISO 4217 code, e.g. EUR.")] = None,
            wallet_ids: Annotated[
                list[str] | None, Field(description="Wallet ids the budget applies to.")
            ] = None,
            category_ids: Annotated[
                list[str] | None, Field(description="Category ids the budget tracks.")
            ] = None,
            starts_at: Annotated[str | None, Field(description="Start date, YYYY-MM-DD.")] = None,
            ends_at: Annotated[str | None, Field(description="End date, YYYY-MM-DD.")] = None,
        ) -> dict[str, Any]:
            """Create a budget. Writes to the user's real Spendee account."""
            ctx.require_token()
            ctx.require_capability(CAP_BUDGETS_WRITE)
            request = BudgetCreateRequest(
                name=name,
                amount=amount,  # type: ignore[arg-type]
                period=period,
                currency=currency,
                wallet_ids=wallet_ids or [],
                category_ids=category_ids or [],
                starts_at=starts_at,  # type: ignore[arg-type]
                ends_at=ends_at,  # type: ignore[arg-type]
            )
            budget = await ctx.budgets.create_budget(request)
            return ok_response(
                budget.to_json_dict(), capabilities=ctx.capabilities(), count=1, action="created"
            )

        registered.append("spendee_create_budget")

        @mcp.tool(name="spendee_update_budget", tags={"spendee", "budgets", "write"})
        @tool_handler
        async def spendee_update_budget(
            budget_id: Annotated[str, Field(description="Budget id to update.")],
            name: Annotated[str | None, Field(description="New name.")] = None,
            amount: Annotated[float | None, Field(description="New limit, positive.", gt=0)] = None,
            period: Annotated[
                Literal["weekly", "monthly", "yearly", "custom"] | None,
                Field(description="New period."),
            ] = None,
            wallet_ids: Annotated[
                list[str] | None, Field(description="Replacement wallet id list.")
            ] = None,
            category_ids: Annotated[
                list[str] | None, Field(description="Replacement category id list.")
            ] = None,
            starts_at: Annotated[
                str | None, Field(description="New start date, YYYY-MM-DD.")
            ] = None,
            ends_at: Annotated[str | None, Field(description="New end date, YYYY-MM-DD.")] = None,
        ) -> dict[str, Any]:
            """Partially update a budget. Only the fields you pass are changed."""
            ctx.require_token()
            ctx.require_capability(CAP_BUDGETS_WRITE)
            request = BudgetUpdateRequest(
                budget_id=budget_id,
                name=name,
                amount=amount,  # type: ignore[arg-type]
                period=period,
                wallet_ids=wallet_ids,
                category_ids=category_ids,
                starts_at=starts_at,  # type: ignore[arg-type]
                ends_at=ends_at,  # type: ignore[arg-type]
            )
            budget = await ctx.budgets.update_budget(request)
            return ok_response(
                budget.to_json_dict(), capabilities=ctx.capabilities(), count=1, action="updated"
            )

        registered.append("spendee_update_budget")

    if ctx.settings.enable_delete_tools:

        @mcp.tool(name="spendee_delete_budget", tags={"spendee", "budgets", "delete"})
        @tool_handler
        async def spendee_delete_budget(
            budget_id: Annotated[str, Field(description="Budget id to delete.")],
            confirm: Annotated[
                bool, Field(description="Must be true. Guard against accidental deletion.")
            ] = False,
        ) -> dict[str, Any]:
            """Permanently delete a budget. Irreversible — ask the user first."""
            ctx.require_token()
            ctx.require_capability(CAP_BUDGETS_DELETE)
            if not confirm:
                raise ValidationError(
                    "Deletion requires confirm=true. Ask the user to confirm before retrying.",
                    details={"budget_id": budget_id},
                )
            result = await ctx.budgets.delete_budget(budget_id)
            return ok_response(result, capabilities=ctx.capabilities(), count=1, action="deleted")

        registered.append("spendee_delete_budget")

    return registered


__all__ = ["register_budget_tools"]

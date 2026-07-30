"""Category MCP tools."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from pydantic import Field

from ..config import CAP_CATEGORIES_READ
from ..models.common import ok_response
from . import ToolContext, tool_handler


def register_category_tools(mcp: FastMCP, ctx: ToolContext) -> list[str]:
    """Register category tools; returns the names registered."""

    @mcp.tool(name="spendee_list_categories", tags={"spendee", "categories", "read"})
    @tool_handler
    async def spendee_list_categories(
        wallet_id: Annotated[
            str | None,
            Field(description="Optional wallet id to scope categories to a single wallet."),
        ] = None,
        kind: Annotated[
            Literal["expense", "income", "any"],
            Field(description="Filter by category kind. 'any' returns all categories."),
        ] = "any",
    ) -> dict[str, Any]:
        """List transaction categories, optionally scoped to one wallet.

        Category ids from this tool are what spendee_create_transaction expects.
        The kind (expense/income) is inferred from the upstream payload and may be
        reported as "unknown" when Spendee omits the marker.
        """
        ctx.require_token()
        ctx.require_capability(CAP_CATEGORIES_READ)
        categories = await ctx.categories.list_categories(wallet_id, kind=kind)
        return ok_response(
            [category.to_json_dict() for category in categories],
            capabilities=ctx.capabilities(),
            wallet_id=wallet_id,
            kind=kind,
        )

    @mcp.tool(name="spendee_get_category", tags={"spendee", "categories", "read"})
    @tool_handler
    async def spendee_get_category(
        category_id: Annotated[str, Field(description="Category id to look up.")],
        wallet_id: Annotated[
            str | None,
            Field(description="Optional wallet id, when the category is wallet-scoped."),
        ] = None,
    ) -> dict[str, Any]:
        """Get one category by id.

        Spendee exposes no single-category endpoint, so this resolves the id
        against the category list for the given wallet.
        """
        ctx.require_token()
        ctx.require_capability(CAP_CATEGORIES_READ)
        category = await ctx.categories.get_category(category_id, wallet_id)
        return ok_response(category.to_json_dict(), capabilities=ctx.capabilities(), count=1)

    return ["spendee_list_categories", "spendee_get_category"]


__all__ = ["register_category_tools"]

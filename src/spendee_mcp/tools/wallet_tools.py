"""Wallet MCP tools."""

from __future__ import annotations

from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from ..config import CAP_WALLETS_READ
from ..models.common import ok_response
from . import ToolContext, tool_handler


def register_wallet_tools(mcp: FastMCP, ctx: ToolContext) -> list[str]:
    """Register wallet tools; returns the names registered."""

    @mcp.tool(name="spendee_list_wallets", tags={"spendee", "wallets", "read"})
    @tool_handler
    async def spendee_list_wallets() -> dict[str, Any]:
        """List every Spendee wallet (account) visible to the authenticated user.

        Use this first: wallet ids returned here are required by the transaction
        and category tools. Each wallet includes id, name, currency and — when
        Spendee provides it — the current balance.
        """
        ctx.require_token()
        wallets = await ctx.wallets.list_wallets()
        return ok_response(
            [wallet.to_json_dict() for wallet in wallets],
            capabilities=ctx.capabilities(),
        )

    @mcp.tool(name="spendee_get_wallet", tags={"spendee", "wallets", "read"})
    @tool_handler
    async def spendee_get_wallet(
        wallet_id: Annotated[
            str, Field(description="Wallet id, as returned by spendee_list_wallets.")
        ],
    ) -> dict[str, Any]:
        """Get one wallet by id, including currency and balance when available.

        Falls back to a filtered wallet list if the single-wallet endpoint is
        unavailable, so a stale upstream route degrades rather than fails.
        """
        ctx.require_token()
        ctx.require_capability(CAP_WALLETS_READ)
        wallet = await ctx.wallets.get_wallet(wallet_id)
        return ok_response(wallet.to_json_dict(), capabilities=ctx.capabilities(), count=1)

    return ["spendee_list_wallets", "spendee_get_wallet"]


__all__ = ["register_wallet_tools"]

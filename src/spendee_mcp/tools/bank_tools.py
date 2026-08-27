"""Bank-login MCP tools: list connections, trigger the "Sync account" refresh.

Listing is always registered; the sync trigger is gated behind
``SPENDEE_ENABLE_SYNC_TOOLS`` because it mutates state at the aggregator (it
queues a real poll of the user's bank), even though it deletes nothing.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from ..config import CAP_BANKS_READ, CAP_BANKS_SYNC
from ..models.common import ok_response
from . import ToolContext, tool_handler


def register_bank_tools(mcp: FastMCP, ctx: ToolContext) -> list[str]:
    """Register bank tools; returns the names registered."""
    registered: list[str] = []

    @mcp.tool(name="spendee_list_bank_logins", tags={"spendee", "banks", "read"})
    @tool_handler
    async def spendee_list_bank_logins() -> dict[str, Any]:
        """List connected bank accounts (logins) and whether each can be refreshed.

        ``refresh_possible`` is the aggregator's own throttle: banks limit how
        often they may be polled, so a false here is expected between syncs.
        """
        ctx.require_auth()
        ctx.require_capability(CAP_BANKS_READ)
        logins = await ctx.banks.list_logins()
        return ok_response(
            [login.to_json_dict() for login in logins],
            capabilities=ctx.capabilities(),
        )

    registered.append("spendee_list_bank_logins")

    if ctx.settings.enable_sync_tools:

        @mcp.tool(name="spendee_sync_bank_login", tags={"spendee", "banks", "sync"})
        @tool_handler
        async def spendee_sync_bank_login(
            login_id: Annotated[
                str | None,
                Field(
                    description=(
                        "Bank login id to refresh (from spendee_list_bank_logins). "
                        "Omit to refresh every login that currently allows it."
                    )
                ),
            ] = None,
            wallet_id: Annotated[
                str | None,
                Field(
                    description=(
                        "Wallet fed by that login; resolved automatically when omitted. "
                        "Only used with login_id."
                    )
                ),
            ] = None,
        ) -> dict[str, Any]:
            """Trigger Spendee's own bank sync (the web app's "Sync account").

            The refresh runs asynchronously on Spendee's side; new transactions
            appear in the wallet once the bank answers. A result with status
            'action_required' means the bank wants an interactive
            re-authentication that only the user can complete at the given URL.
            """
            ctx.require_auth()
            ctx.require_capability(CAP_BANKS_SYNC)
            if login_id is not None:
                result = await ctx.banks.sync_login(login_id, wallet_id=wallet_id)
                return ok_response(
                    result.to_json_dict(),
                    capabilities=ctx.capabilities(),
                    count=1,
                    action="sync_requested",
                )
            results = await ctx.banks.sync_all()
            return ok_response(
                [result.to_json_dict() for result in results],
                capabilities=ctx.capabilities(),
                action="sync_requested",
            )

        registered.append("spendee_sync_bank_login")

    return registered


__all__ = ["register_bank_tools"]

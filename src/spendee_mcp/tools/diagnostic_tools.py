"""Diagnostic MCP tools: health check and runtime capability discovery.

These are the only tools that work without a token — they exist precisely to
explain *why* the others do not.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from ..clients.spendee_client import endpoint_registry
from ..models.common import ok_response
from . import ToolContext, tool_handler

#: Endpoints probed by the diagnostics: read-only, cheap, non-mutating.
_PROBE_KEYS = ("wallet_list",)


def _hints(ctx: ToolContext, probes: list[dict[str, Any]]) -> list[str]:
    """Turn probe symptoms into the next concrete thing to try.

    The mapping is empirical: probing the live API showed that a request without
    ``Api-Uuid`` is answered ``api.unauthorized``, while the same request with it
    reaches ``api.forbidden`` — i.e. the client gate is passed and only the user
    credentials are missing.
    """
    hints: list[str] = []
    services = {str((probe.get("body_error") or {}).get("service") or "") for probe in probes}

    identity_headers = {"Api-Uuid", "Device-Uuid"} & set(ctx.settings.configured_client_headers)
    if any("unauthorized" in service for service in services):
        if not identity_headers:
            hints.append(
                "Spendee answered 'api.unauthorized'. This server sent no client-identity "
                "header, and the API rejects such calls before looking at the token. Set "
                "SPENDEE_DEVICE_UUID (what the web client sends) or SPENDEE_API_UUID (mobile) "
                "from a real Spendee session."
            )
        else:
            hints.append(
                "Spendee answered 'api.unauthorized' even though "
                f"{', '.join(sorted(identity_headers))} was sent. The value may be stale, or "
                "it does not match the client this token was issued for."
            )

    if any("forbidden" in service for service in services):
        hints.append(
            "Spendee answered 'api.forbidden': the client identity was accepted but the "
            "user credentials were not. Check SPENDEE_TOKEN — it expires."
        )

    if not ctx.settings.is_authenticated:
        hints.append(
            "No credentials configured; only the diagnostic tools can work. Set "
            "SPENDEE_TOKEN, or SPENDEE_EMAIL and SPENDEE_PASSWORD for Firebase sign-in."
        )
    elif ctx.settings.auth_mode == "firebase":
        hints.append(
            "Signing in through Firebase. This only works for accounts that have a "
            "password — an account created with Google/Apple/Facebook has none."
        )

    return hints


def register_diagnostic_tools(
    mcp: FastMCP,
    ctx: ToolContext,
    registered_tools: Callable[[], list[str]],
) -> list[str]:
    """Register diagnostic tools.

    ``registered_tools`` is a callable so the tool list can be filled in after
    every registration pass has run.
    """

    @mcp.tool(name="spendee_health_check", tags={"spendee", "diagnostics"})
    @tool_handler
    async def spendee_health_check(
        probe: Annotated[
            bool,
            Field(description="Also send one read-only request to Spendee to verify reachability."),
        ] = True,
    ) -> dict[str, Any]:
        """Check server configuration and Spendee API reachability.

        Reports whether a token is configured, whether the base URL answers, and
        whether that answer is authenticated. Run this first when other tools
        return authentication or not_found errors.
        """
        checks: list[dict[str, Any]] = [
            {
                "name": "credentials_configured",
                "ok": ctx.settings.is_authenticated,
                "detail": {
                    "firebase": ("SPENDEE_EMAIL/SPENDEE_PASSWORD set; signing in through Firebase"),
                    "static_token": "SPENDEE_TOKEN is set",
                    "none": (
                        "no credentials: set SPENDEE_TOKEN, or SPENDEE_EMAIL and SPENDEE_PASSWORD"
                    ),
                }[ctx.settings.auth_mode],
            },
            {
                "name": "base_url",
                "ok": True,
                "detail": ctx.settings.base_url,
            },
            {
                "name": "client_headers",
                "ok": True,
                "detail": (
                    "sending: " + ", ".join(ctx.settings.configured_client_headers)
                    if ctx.settings.configured_client_headers
                    else "none configured (without one, every call is api.unauthorized)"
                ),
            },
        ]

        probes: list[dict[str, Any]] = []
        if probe:
            for key in _PROBE_KEYS:
                probes.append(await ctx.client.probe(key))
            reachable = any(item.get("reachable") for item in probes)
            authenticated = any(item.get("authenticated") for item in probes)
            checks.append(
                {
                    "name": "api_reachable",
                    "ok": reachable,
                    "detail": (
                        "Spendee responded"
                        if reachable
                        else "No response from SPENDEE_BASE_URL — check the URL and network"
                    ),
                }
            )
            checks.append(
                {
                    "name": "api_authenticated",
                    "ok": authenticated,
                    "detail": (
                        "Credentials accepted"
                        if authenticated
                        else "Spendee answered but rejected the credentials (401/403)"
                    ),
                }
            )

        healthy = all(check["ok"] for check in checks)
        return ok_response(
            {
                "status": "healthy" if healthy else "degraded",
                "checks": checks,
                "probes": probes,
                "hints": _hints(ctx, probes),
                "config": ctx.settings.safe_summary(),
            },
            capabilities=ctx.capabilities(),
            count=1,
        )

    @mcp.tool(name="spendee_discover_capabilities", tags={"spendee", "diagnostics"})
    @tool_handler
    async def spendee_discover_capabilities(
        probe_endpoints: Annotated[
            bool,
            Field(
                description=(
                    "Send read-only requests to check which endpoints currently answer. "
                    "Slower, but detects stale routes."
                )
            ),
        ] = False,
    ) -> dict[str, Any]:
        """Report which Spendee tools and endpoints are active right now.

        Capabilities are driven by the SPENDEE_ENABLE_* environment flags. Write
        and delete tools are off by default: if a tool you expect is missing from
        `enabled_tools`, the corresponding flag is disabled on the server.
        """
        flags = {
            "write_tools": ctx.settings.enable_write_tools,
            "delete_tools": ctx.settings.enable_delete_tools,
            "budget_tools": ctx.settings.enable_budget_tools,
            "sync_tools": ctx.settings.enable_sync_tools,
        }

        probes: list[dict[str, Any]] = []
        if probe_endpoints:
            for key in _PROBE_KEYS:
                probes.append(await ctx.client.probe(key))

        return ok_response(
            {
                "capabilities": ctx.capabilities(),
                "flags": flags,
                "enabled_tools": registered_tools(),
                "endpoints": endpoint_registry(),
                "probes": probes,
                "notes": [
                    "This is an unofficial integration; endpoint paths are unverified and "
                    "may change without notice.",
                    "Disabled tools are not registered at all — restart the server after "
                    "changing a SPENDEE_ENABLE_* flag.",
                ],
            },
            capabilities=ctx.capabilities(),
            count=1,
        )

    return ["spendee_health_check", "spendee_discover_capabilities"]


__all__ = ["register_diagnostic_tools"]

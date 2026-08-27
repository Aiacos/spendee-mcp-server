"""MCP server assembly and entrypoint.

The protocol layer lives here and nowhere else: swapping FastMCP for another MCP
SDK, or stdio for HTTP, should not require touching clients, services or models.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field

import httpx
from fastmcp import FastMCP
from fastmcp.server.auth.auth import ClientRegistrationOptions, RevocationOptions

from .auth import SharedSecretOAuthProvider
from .clients.spendee_client import SpendeeClient
from .config import Settings, get_settings
from .logging_config import configure_logging, get_logger
from .tools import ToolContext
from .tools.bank_tools import register_bank_tools
from .tools.budget_tools import register_budget_tools
from .tools.category_tools import register_category_tools
from .tools.diagnostic_tools import register_diagnostic_tools
from .tools.transaction_tools import register_transaction_tools
from .tools.wallet_tools import register_wallet_tools
from .utils.state import build_state_store

logger = get_logger(__name__)

SERVER_NAME = "spendee-mcp-server"

INSTRUCTIONS = """\
Unofficial MCP server for Spendee (personal finance: wallets, categories,
transactions, budgets).

Start from spendee_list_wallets: nearly every other tool needs a wallet id.
Amounts follow Spendee's sign convention — negative is an expense.

This server talks to a real financial account. Write and delete tools are
disabled by default; when enabled, confirm wallet, amount and date with the user
before calling them, and never delete without explicit confirmation.

If a tool fails, call spendee_health_check: it distinguishes a missing token from
an unreachable API from a stale endpoint path.
"""


@dataclass
class ServerBundle:
    """Everything the entrypoint (or a test) needs to drive the server."""

    mcp: FastMCP
    context: ToolContext
    settings: Settings
    tools: list[str] = field(default_factory=list)


def build_oauth_provider(settings: Settings) -> SharedSecretOAuthProvider | None:
    """Build the OAuth layer, or ``None`` when it is disabled (the default).

    ``Settings`` already validates that ``public_url``/``oauth_password`` are
    present when ``enable_oauth`` is true, so this only has to wire them up.
    """
    if not settings.enable_oauth:
        return None
    return SharedSecretOAuthProvider(
        base_url=settings.public_url,  # type: ignore[arg-type]
        password=settings.oauth_password_value,  # type: ignore[arg-type]
        static_client_id=settings.oauth_client_id,
        static_client_secret=settings.oauth_client_secret_value,
        static_redirect_uris=settings.oauth_redirect_uri_list,
        # Without this, every restart logs the connected client out: the
        # parent class keeps clients and tokens in memory only.
        state_store=build_state_store(settings.state_directory, "oauth_state.json", label="oauth"),
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=True),
    )


def build_server(
    settings: Settings | None = None,
    *,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> ServerBundle:
    """Wire configuration, client, services and tools into an MCP server.

    Args:
        settings: configuration override; defaults to the environment.
        http_transport: injectable ``httpx`` transport, used by tests.
    """
    settings = settings or get_settings()
    client = SpendeeClient(settings, transport=http_transport)
    context = ToolContext(settings=settings, client=client)

    oauth_provider = build_oauth_provider(settings)
    mcp = FastMCP(name=SERVER_NAME, instructions=INSTRUCTIONS, auth=oauth_provider)
    if oauth_provider is not None:
        oauth_provider.register_routes(mcp)

    tools: list[str] = []
    tools += register_wallet_tools(mcp, context)
    tools += register_category_tools(mcp, context)
    tools += register_transaction_tools(mcp, context)
    tools += register_budget_tools(mcp, context)
    tools += register_bank_tools(mcp, context)
    # Diagnostics register last so they can report the full tool list.
    tools += register_diagnostic_tools(mcp, context, lambda: sorted(tools))

    return ServerBundle(mcp=mcp, context=context, settings=settings, tools=tools)


def _run(bundle: ServerBundle) -> None:
    """Start the configured transport, tolerating FastMCP transport renames."""
    settings = bundle.settings
    if settings.transport == "stdio":
        bundle.mcp.run(transport="stdio")
        return

    kwargs = {"host": settings.http_host, "port": settings.http_port}
    transport_names = ("http", "streamable-http") if settings.transport == "http" else ("sse",)
    last_error: Exception | None = None
    for name in transport_names:
        try:
            bundle.mcp.run(transport=name, **kwargs)  # type: ignore[arg-type]
            return
        except (ValueError, TypeError) as exc:  # unsupported alias in this FastMCP version
            last_error = exc
            logger.warning("transport_alias_rejected", transport=name, reason=str(exc))
    raise RuntimeError(f"Could not start MCP transport {settings.transport!r}: {last_error}")


def main() -> None:
    """Console entrypoint: ``python -m spendee_mcp.server``."""
    try:
        settings = get_settings()
    except Exception as exc:  # configuration errors must be readable, not a traceback
        configure_logging()
        logger.error("invalid_configuration", reason=str(exc))
        print(f"Invalid configuration: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    configure_logging(level=settings.log_level, log_format=settings.log_format)
    bundle = build_server(settings)

    logger.info(
        "server_started",
        server=SERVER_NAME,
        transport=settings.transport,
        write_tools=settings.enable_write_tools,
        delete_tools=settings.enable_delete_tools,
        budget_tools=settings.enable_budget_tools,
        sync_tools=settings.enable_sync_tools,
        auth_mode=settings.auth_mode,
        state_dir=settings.state_directory,
        base_url=settings.base_url,
        oauth_enabled=settings.enable_oauth,
        oauth_public_url=settings.public_url if settings.enable_oauth else None,
        tools=sorted(bundle.tools),
    )
    if not settings.is_authenticated:
        logger.warning(
            "credentials_missing",
            hint=(
                "Set SPENDEE_TOKEN, or SPENDEE_EMAIL and SPENDEE_PASSWORD; only diagnostic "
                "tools will work without credentials."
            ),
        )
    if not settings.persistence_enabled and (
        settings.enable_oauth or settings.auth_mode == "firebase"
    ):
        logger.info(
            "state_not_persisted",
            hint=(
                "SPENDEE_STATE_DIR is unset: a rotated Firebase refresh token and any OAuth "
                "authorization are lost on restart. Point it at a writable volume to keep them."
            ),
        )

    if settings.auth_mode == "firebase" and settings.has_token:
        logger.warning(
            "credentials_ambiguous",
            hint="Both SPENDEE_TOKEN and SPENDEE_EMAIL/PASSWORD are set; Firebase sign-in wins.",
        )

    _run(bundle)


if __name__ == "__main__":
    main()

"""Capability flags must actually hide tools, not merely refuse them."""

from __future__ import annotations

import pytest

from spendee_mcp.errors import CapabilityDisabledError
from tests.conftest import call_tool, json_handler, make_bundle

READ_TOOLS = {
    "spendee_list_wallets",
    "spendee_get_wallet",
    "spendee_list_categories",
    "spendee_get_category",
    "spendee_list_transactions",
    "spendee_get_transaction",
    "spendee_health_check",
    "spendee_discover_capabilities",
    "spendee_list_bank_logins",
}
SYNC_TOOLS = {"spendee_sync_bank_login"}
WRITE_TOOLS = {
    "spendee_create_transaction",
    "spendee_update_transaction",
    "spendee_create_budget",
    "spendee_update_budget",
}
DELETE_TOOLS = {"spendee_delete_transaction", "spendee_delete_budget"}


async def registered(bundle) -> set[str]:
    return {tool.name for tool in await bundle.mcp.list_tools()}


async def test_default_server_is_read_only():
    bundle, _ = make_bundle()
    names = await registered(bundle)

    assert READ_TOOLS | {"spendee_list_budgets"} == names
    assert not names & WRITE_TOOLS
    assert not names & DELETE_TOOLS
    assert not names & SYNC_TOOLS


async def test_write_flag_registers_write_tools_only():
    bundle, _ = make_bundle(SPENDEE_ENABLE_WRITE_TOOLS=True)
    names = await registered(bundle)

    assert WRITE_TOOLS <= names
    assert not names & DELETE_TOOLS


async def test_delete_flag_registers_delete_tools():
    bundle, _ = make_bundle(SPENDEE_ENABLE_WRITE_TOOLS=True, SPENDEE_ENABLE_DELETE_TOOLS=True)
    names = await registered(bundle)

    assert DELETE_TOOLS <= names


async def test_budget_flag_removes_the_whole_budget_group():
    bundle, _ = make_bundle(
        SPENDEE_ENABLE_BUDGET_TOOLS=False,
        SPENDEE_ENABLE_WRITE_TOOLS=True,
        SPENDEE_ENABLE_DELETE_TOOLS=True,
    )
    names = await registered(bundle)

    assert not {name for name in names if "budget" in name}
    assert "spendee_create_transaction" in names


async def test_disabled_tool_is_unreachable_and_guarded():
    bundle, transport = make_bundle()

    # First line of defence: the tool is not in the registry at all.
    assert await bundle.mcp.get_tool("spendee_create_transaction") is None

    # Second line of defence: the capability guard the tool body would hit.
    with pytest.raises(CapabilityDisabledError) as excinfo:
        bundle.context.require_capability("transactions:write")

    assert excinfo.value.details["capability"] == "transactions:write"
    assert transport.call_count == 0


async def test_discover_capabilities_reports_flags_and_tools():
    bundle, _ = make_bundle(json_handler({"result": []}), SPENDEE_ENABLE_WRITE_TOOLS=True)
    result = await call_tool(bundle, "spendee_discover_capabilities")

    assert result["ok"] is True
    data = result["data"]
    assert data["flags"] == {
        "write_tools": True,
        "delete_tools": False,
        "budget_tools": True,
        "sync_tools": False,
    }
    assert "spendee_create_transaction" in data["enabled_tools"]
    assert "spendee_delete_transaction" not in data["enabled_tools"]
    assert data["endpoints"]["wallet_list"]["path"] == "v1/wallet-get-all"


async def test_health_check_reports_missing_token_without_probing():
    bundle, transport = make_bundle(json_handler({"result": []}), SPENDEE_TOKEN="")
    result = await call_tool(bundle, "spendee_health_check", probe=False)

    checks = {check["name"]: check["ok"] for check in result["data"]["checks"]}
    assert checks["credentials_configured"] is False
    assert result["data"]["status"] == "degraded"
    assert transport.call_count == 0


async def test_health_check_probe_detects_rejected_credentials(auth_error_payload):
    bundle, transport = make_bundle(json_handler(auth_error_payload, 401))
    result = await call_tool(bundle, "spendee_health_check", probe=True)

    checks = {check["name"]: check["ok"] for check in result["data"]["checks"]}
    assert checks["credentials_configured"] is True
    assert checks["api_reachable"] is True
    assert checks["api_authenticated"] is False
    assert transport.call_count == 1
    # The report must never echo the credential itself.
    assert "test-token-abc123" not in repr(result)


async def test_health_check_hints_at_the_missing_api_uuid(body_error_payload):
    """api.unauthorized + no Api-Uuid is the exact symptom the hint exists for."""
    bundle, _ = make_bundle(json_handler(body_error_payload))
    result = await call_tool(bundle, "spendee_health_check", probe=True)

    hints = " ".join(result["data"]["hints"])
    assert "SPENDEE_API_UUID" in hints
    header_check = next(c for c in result["data"]["checks"] if c["name"] == "client_headers")
    assert "none configured" in header_check["detail"]


async def test_health_check_hint_changes_once_api_uuid_is_set(body_error_payload):
    bundle, _ = make_bundle(json_handler(body_error_payload), SPENDEE_API_UUID="a-uuid")
    result = await call_tool(bundle, "spendee_health_check", probe=True)

    hints = " ".join(result["data"]["hints"])
    assert "may be stale" in hints
    assert result["data"]["config"]["client_headers"] == ["Api-Uuid"]
    assert "a-uuid" not in repr(result)


async def test_health_check_does_not_report_a_200_error_envelope_as_healthy(
    body_error_payload,
):
    """Regression against the live API's HTTP-200-with-error behaviour."""
    bundle, _ = make_bundle(json_handler(body_error_payload))
    result = await call_tool(bundle, "spendee_health_check", probe=True)

    checks = {check["name"]: check["ok"] for check in result["data"]["checks"]}
    assert checks["api_reachable"] is True
    assert checks["api_authenticated"] is False
    assert result["data"]["status"] == "degraded"

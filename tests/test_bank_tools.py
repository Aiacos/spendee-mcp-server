"""Bank-login tools: listing, the sync trigger, and its capability gate."""

from __future__ import annotations

from tests.conftest import call_tool, make_bundle, route_handler

BANK_HOST = "https://bank.test.local"

LOGINS_PAYLOAD = {
    "result": [
        {
            "id": 77,
            "provider_name": "Demo Bank",
            "provider_code": "demobank_it",
            "country": "IT",
            "refresh_possible": 1,
            "refresh_at": "2026-08-20 10:00:00",
            "wallets": [{"id": "w-1"}],
        }
    ]
}

WAIT_URL = f"{BANK_HOST}/wait?token=abc"
ERROR_URL = f"{BANK_HOST}/finish/error?token=abc"


def sync_bundle(routes, **overrides):
    return make_bundle(
        route_handler(routes),
        SPENDEE_ENABLE_SYNC_TOOLS=True,
        SPENDEE_BANK_API_URL=BANK_HOST,
        **overrides,
    )


async def test_sync_tool_is_absent_without_the_flag():
    bundle, transport = make_bundle()

    assert await bundle.mcp.get_tool("spendee_sync_bank_login") is None
    assert await bundle.mcp.get_tool("spendee_list_bank_logins") is not None
    assert transport.call_count == 0


async def test_list_bank_logins_normalizes_records():
    bundle, transport = make_bundle(route_handler({"banks-get-all": LOGINS_PAYLOAD}))
    result = await call_tool(bundle, "spendee_list_bank_logins")

    assert result["ok"] is True
    login = result["data"][0]
    assert login["id"] == "77"
    assert login["provider_name"] == "Demo Bank"
    assert login["refresh_possible"] is True
    assert login["wallet_ids"] == ["w-1"]
    # The list lives on the main API, not the bank host.
    assert transport.requests[0].url.host == "api.test.local"


async def test_sync_with_explicit_ids_puts_to_the_bank_host():
    bundle, transport = sync_bundle({"refresh": {"url": WAIT_URL}})
    result = await call_tool(bundle, "spendee_sync_bank_login", login_id="77", wallet_id="w-1")

    assert result["ok"] is True
    assert result["data"]["status"] == "started"
    assert result["data"]["url"] == WAIT_URL

    request = transport.requests[0]
    assert request.method == "PUT"
    assert request.url.host == "bank.test.local"
    assert request.url.path == "/v2/logins/refresh"
    assert request.url.params["clientPlatform"] == "WEB"
    body = transport.body_of(0)
    assert body["loginId"] == "77"
    assert "/wallet/w-1/transactions/sync-account/oauth-return" in body["oAuthReturnUrl"]


async def test_sync_resolves_wallet_via_login_list():
    bundle, transport = sync_bundle({"banks-get-all": LOGINS_PAYLOAD, "refresh": {"url": WAIT_URL}})
    result = await call_tool(bundle, "spendee_sync_bank_login", login_id="77")

    assert result["data"]["status"] == "started"
    assert result["data"]["provider_name"] == "Demo Bank"
    body = transport.body_of(-1)
    assert "/wallet/w-1/" in body["oAuthReturnUrl"]


async def test_sync_resolves_wallet_via_detail_when_list_has_none():
    routes = {
        "banks-get-all": {"result": [{"id": 77, "provider": {"name": "Demo Bank"}}]},
        "detail": {"accounts": [{"walletId": 555}]},
        "refresh": {"url": WAIT_URL},
    }
    bundle, transport = sync_bundle(routes)
    result = await call_tool(bundle, "spendee_sync_bank_login", login_id="77")

    assert result["data"]["status"] == "started"
    detail_request = next(r for r in transport.requests if "detail" in r.url.path)
    assert detail_request.method == "GET"
    assert detail_request.url.params["bankLoginId"] == "77"
    body = transport.body_of(-1)
    assert "/wallet/555/" in body["oAuthReturnUrl"]


async def test_sync_all_skips_throttled_logins():
    routes = {
        "banks-get-all": {
            "result": [
                {"id": 1, "refresh_possible": 0, "provider_name": "Throttled Bank"},
                {"id": 2, "refresh_possible": 1, "wallets": [{"id": "w-9"}]},
            ]
        },
        "refresh": {"url": WAIT_URL},
    }
    bundle, transport = sync_bundle(routes)
    result = await call_tool(bundle, "spendee_sync_bank_login")

    statuses = {item["login_id"]: item["status"] for item in result["data"]}
    assert statuses == {"1": "skipped", "2": "started"}
    refresh_calls = [r for r in transport.requests if "refresh" in r.url.path]
    assert len(refresh_calls) == 1


async def test_sync_reports_the_error_url_as_failed():
    bundle, _ = sync_bundle({"refresh": {"url": ERROR_URL}})
    result = await call_tool(bundle, "spendee_sync_bank_login", login_id="77", wallet_id="w-1")

    assert result["ok"] is True
    assert result["data"]["status"] == "failed"


async def test_sync_classifies_an_interactive_url_as_action_required():
    bundle, _ = sync_bundle({"refresh": {"url": f"{BANK_HOST}/connect?token=abc"}})
    result = await call_tool(bundle, "spendee_sync_bank_login", login_id="77", wallet_id="w-1")

    assert result["data"]["status"] == "action_required"

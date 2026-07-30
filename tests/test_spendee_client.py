"""HTTP client: auth headers, error mapping, retry policy, body parsing."""

from __future__ import annotations

import httpx
import pytest

from spendee_mcp.errors import (
    AuthenticationError,
    AuthorizationError,
    NotFoundError,
    RateLimitError,
    SchemaError,
    TransportError,
    UpstreamError,
)
from tests.conftest import json_handler, make_client, sequence_handler


async def test_list_wallets_hits_the_registered_path_with_auth(wallets_payload):
    client, transport = make_client(json_handler(wallets_payload))
    try:
        payload = await client.list_wallets()
    finally:
        await client.aclose()

    assert payload == wallets_payload
    assert transport.path_of() == "/v1/wallet-get-all"
    assert transport.requests[0].headers["Authorization"] == "Bearer test-token-abc123"
    assert transport.requests[0].method == "POST"


async def test_list_transactions_sends_filters_in_the_body():
    from datetime import date

    client, transport = make_client(json_handler({"result": []}))
    try:
        await client.list_transactions(
            wallet_id="w_cash",
            from_date=date(2026, 7, 1),
            to_date=date(2026, 7, 31),
            category_id="c_groceries",
            limit=10,
            offset=20,
        )
    finally:
        await client.aclose()

    body = transport.body_of()
    # snake_case: verified against the live API. The API silently ignores
    # unknown keys, so a camelCase filter returned the WRONG wallet's data.
    assert body == {
        "wallet_id": "w_cash",
        "limit": 10,
        "offset": 20,
        "start_date": "2026-07-01",
        "end_date": "2026-07-31",
        "category_id": "c_groceries",
    }


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, AuthenticationError),
        (403, AuthorizationError),
        (404, NotFoundError),
        (400, UpstreamError),
        (500, UpstreamError),
    ],
)
async def test_http_errors_map_to_domain_errors(status_code, expected, auth_error_payload):
    client, transport = make_client(json_handler(auth_error_payload, status_code))
    try:
        with pytest.raises(expected) as excinfo:
            await client.list_wallets()
    finally:
        await client.aclose()

    error = excinfo.value
    assert error.details["status_code"] == status_code
    assert error.details["path"] == "v1/wallet-get-all"
    assert error.details["upstream_message"] == "Invalid or expired access token"
    # Deterministic failures must not be retried.
    assert transport.call_count == 1


async def test_error_envelope_never_leaks_the_token(auth_error_payload):
    client, _ = make_client(json_handler(auth_error_payload, 401))
    try:
        with pytest.raises(AuthenticationError) as excinfo:
            await client.list_wallets()
    finally:
        await client.aclose()

    assert "test-token-abc123" not in repr(excinfo.value.to_dict())


async def test_rate_limit_is_retried_then_surfaced():
    client, transport = make_client(
        json_handler({"message": "slow down"}, 429), SPENDEE_RETRY_ATTEMPTS=3
    )
    try:
        with pytest.raises(RateLimitError):
            await client.list_wallets()
    finally:
        await client.aclose()

    assert transport.call_count == 3


async def test_transient_failure_recovers_on_retry(wallets_payload):
    client, transport = make_client(
        sequence_handler([(503, {"message": "unavailable"}), (200, wallets_payload)])
    )
    try:
        payload = await client.list_wallets()
    finally:
        await client.aclose()

    assert payload == wallets_payload
    assert transport.call_count == 2


async def test_non_json_success_body_raises_schema_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>Spendee</body></html>")

    client, _ = make_client(handler)
    try:
        with pytest.raises(SchemaError) as excinfo:
            await client.list_wallets()
    finally:
        await client.aclose()

    assert "<html>" in excinfo.value.details["body_snippet"]


async def test_network_failure_maps_to_transport_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failure", request=request)

    client, transport = make_client(handler, SPENDEE_RETRY_ATTEMPTS=2)
    try:
        with pytest.raises(TransportError) as excinfo:
            await client.list_wallets()
    finally:
        await client.aclose()

    assert excinfo.value.details["reason"] == "ConnectError"
    assert transport.call_count == 2


async def test_empty_body_is_parsed_as_none():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(204)

    client, _ = make_client(handler)
    try:
        assert await client.delete_budget("b_food") is None
    finally:
        await client.aclose()


async def test_http_200_error_envelope_is_an_authentication_error(body_error_payload):
    """The live API rejects bad credentials with HTTP 200 + an error envelope."""
    client, transport = make_client(json_handler(body_error_payload))
    try:
        with pytest.raises(AuthenticationError) as excinfo:
            await client.list_wallets()
    finally:
        await client.aclose()

    details = excinfo.value.details
    assert details["status_code"] == 200
    assert details["upstream_service"] == "api.unauthorized"
    # The upstream message says "Not found"; the service marker must win.
    assert details["upstream_message"] == "Not found"
    assert transport.call_count == 1


@pytest.mark.parametrize(
    ("service", "expected_advice"),
    [
        # Observed live: no Api-Uuid -> the client-identity gate rejects the call.
        ("api.unauthorized", "SPENDEE_API_UUID"),
        # Observed live: Api-Uuid present, bad token -> credentials rejected.
        ("api.forbidden", "SPENDEE_TOKEN"),
    ],
)
async def test_auth_markers_give_gate_specific_advice(service, expected_advice):
    payload = {
        "status": "ERROR",
        "error": {"code": 15, "message": "Not permitted"},
        "service": service,
        "result": None,
    }
    client, _ = make_client(json_handler(payload))
    try:
        with pytest.raises(AuthenticationError) as excinfo:
            await client.list_wallets()
    finally:
        await client.aclose()

    assert expected_advice in excinfo.value.message
    assert excinfo.value.details["upstream_service"] == service


async def test_error_envelope_without_auth_marker_maps_by_message():
    payload = {
        "status": "ERROR",
        "error": {"code": 5, "message": "Not found"},
        "service": "api.wallet",
        "result": None,
    }
    client, _ = make_client(json_handler(payload))
    try:
        with pytest.raises(NotFoundError):
            await client.list_wallets()
    finally:
        await client.aclose()


async def test_successful_body_is_not_mistaken_for_an_error(wallets_payload):
    """A record containing an 'error' key must not trip the envelope detector."""
    payload = {"status": "OK", "result": [{"id": "w_1", "name": "Cash", "error": None}]}
    client, _ = make_client(json_handler(payload))
    try:
        assert await client.list_wallets() == payload
    finally:
        await client.aclose()


async def test_probe_reports_status_without_raising(auth_error_payload):
    client, _ = make_client(json_handler(auth_error_payload, 401))
    try:
        result = await client.probe("wallet_list")
    finally:
        await client.aclose()

    assert result["reachable"] is True
    assert result["status_code"] == 401
    assert result["authenticated"] is False


async def test_probe_sees_through_a_200_error_envelope(body_error_payload):
    """Regression: a 200 + api.unauthorized body used to read as authenticated."""
    client, _ = make_client(json_handler(body_error_payload))
    try:
        result = await client.probe("wallet_list")
    finally:
        await client.aclose()

    assert result["status_code"] == 200
    assert result["reachable"] is True
    assert result["authenticated"] is False
    assert result["ok"] is False
    assert result["body_error"]["service"] == "api.unauthorized"


async def test_client_identity_headers_are_sent_when_configured(wallets_payload):
    client, transport = make_client(
        json_handler(wallets_payload),
        SPENDEE_API_UUID="api-uuid-value",
        SPENDEE_DEVICE_UUID="device-uuid-value",
        SPENDEE_PLATFORM="android",
        SPENDEE_VERSION="4.9.0",
    )
    try:
        await client.list_wallets()
    finally:
        await client.aclose()

    headers = transport.requests[0].headers
    assert headers["Api-Uuid"] == "api-uuid-value"
    assert headers["Device-Uuid"] == "device-uuid-value"
    assert headers["Spendee-Platform"] == "android"
    assert headers["Spendee-Version"] == "4.9.0"
    # The token header must survive alongside them.
    assert headers["Authorization"] == "Bearer test-token-abc123"


async def test_unset_client_identity_headers_are_absent(wallets_payload):
    client, transport = make_client(json_handler(wallets_payload))
    try:
        await client.list_wallets()
    finally:
        await client.aclose()

    sent = {key.lower() for key in transport.requests[0].headers}
    assert not sent & {"api-uuid", "device-uuid", "spendee-platform", "spendee-version"}


async def test_unauthenticated_client_sends_no_auth_header():
    client, transport = make_client(json_handler({"result": []}), SPENDEE_TOKEN="")
    try:
        await client.list_wallets()
    finally:
        await client.aclose()

    assert "authorization" not in {k.lower() for k in transport.requests[0].headers}

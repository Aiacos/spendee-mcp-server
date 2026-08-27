"""Transaction tools: envelope shape, input validation, write safety."""

from __future__ import annotations

import pytest

from tests.conftest import call_tool, json_handler, make_bundle, route_handler, sequence_handler

WRITE_ON = {"SPENDEE_ENABLE_WRITE_TOOLS": True}
DELETE_ON = {"SPENDEE_ENABLE_WRITE_TOOLS": True, "SPENDEE_ENABLE_DELETE_TOOLS": True}


async def test_list_transactions_returns_normalised_envelope(transactions_payload):
    bundle, _ = make_bundle(json_handler(transactions_payload))
    result = await call_tool(bundle, "spendee_list_transactions", wallet_id="w_cash", limit=10)

    assert result["ok"] is True
    # The id-less record in the fixture is dropped, not fatal.
    assert result["meta"]["count"] == 3
    assert result["meta"]["pagination"] == {
        "limit": 10,
        "offset": 0,
        "returned": 3,
        "has_more": False,
        "next_offset": None,
    }
    assert "transactions:read" in result["meta"]["capabilities"]

    first = result["data"][0]
    assert first["id"] == "t_1"
    assert first["amount"] == -12.5
    assert first["type"] == "expense"
    assert first["category_name"] == "Groceries"

    # Alternative key spellings are normalised to the same contract.
    second = result["data"][1]
    assert second["id"] == "t_2"
    assert second["amount"] == 1500.0
    assert second["type"] == "income"
    assert second["note"] == "July salary"


async def test_list_transactions_filters_by_category_client_side(transactions_payload):
    bundle, _ = make_bundle(json_handler(transactions_payload))
    result = await call_tool(
        bundle, "spendee_list_transactions", wallet_id="w_cash", category_id="c_groceries"
    )

    assert [item["id"] for item in result["data"]] == ["t_1", "t_3"]


@pytest.mark.parametrize(
    ("kwargs", "expected_fragment"),
    [
        ({"wallet_id": "w_cash", "limit": 0}, "limit"),
        ({"wallet_id": "w_cash", "offset": -1}, "offset"),
        ({"wallet_id": "w_cash", "from_date": "not-a-date"}, "from_date"),
        ({"wallet_id": "w_cash", "from_date": "2026-08-01", "to_date": "2026-07-01"}, "to_date"),
        ({"wallet_id": ""}, "wallet_id"),
    ],
)
async def test_invalid_list_input_returns_validation_error(kwargs, expected_fragment):
    bundle, transport = make_bundle(json_handler({"result": []}))
    result = await call_tool(bundle, "spendee_list_transactions", **kwargs)

    assert result["ok"] is False
    assert result["error"]["type"] == "validation_error"
    assert expected_fragment in repr(result["error"])
    # Bad input must never reach the network.
    assert transport.call_count == 0


async def test_missing_credentials_is_a_configuration_error():
    """Neither a captured token nor login credentials: fail before any request."""
    bundle, transport = make_bundle(json_handler({"result": []}), SPENDEE_TOKEN="")
    result = await call_tool(bundle, "spendee_list_transactions", wallet_id="w_cash")

    assert result["ok"] is False
    assert result["error"]["type"] == "configuration_error"
    assert result["error"]["details"]["missing_env"] == [
        "SPENDEE_TOKEN",
        "SPENDEE_EMAIL+SPENDEE_PASSWORD",
    ]
    assert transport.call_count == 0


async def test_upstream_401_becomes_an_authentication_envelope(auth_error_payload):
    bundle, _ = make_bundle(json_handler(auth_error_payload, 401))
    result = await call_tool(bundle, "spendee_list_transactions", wallet_id="w_cash")

    assert result == {
        "ok": False,
        "error": {
            "type": "authentication_error",
            "message": result["error"]["message"],
            "details": result["error"]["details"],
        },
        "meta": {"source": "spendee", "tool": "spendee_list_transactions"},
    }
    assert result["error"]["details"]["status_code"] == 401


async def test_create_transaction_derives_the_sign_from_type():
    created = {
        "id": "t_new",
        "walletId": "w_cash",
        "amount": -12.5,
        "madeAt": "2026-07-30T00:00:00.000Z",
    }
    bundle, transport = make_bundle(
        route_handler({"wallet-create-transaction": {"result": created}}), **WRITE_ON
    )
    result = await call_tool(
        bundle,
        "spendee_create_transaction",
        wallet_id="w_cash",
        amount=12.5,
        type="expense",
        date="2026-07-30",
        currency="eur",
        note="Market",
    )

    assert result["ok"] is True
    assert result["meta"]["action"] == "created"
    assert result["data"]["id"] == "t_new"

    body = transport.body_of()
    assert body["amount"] == -12.5  # positive input, expense sign applied server-side
    assert body["currency"] == "EUR"
    assert body["start_date"] == "2026-07-30T00:00:00.000Z"


async def test_create_transaction_rejects_a_negative_amount():
    bundle, transport = make_bundle(json_handler({"result": {}}), **WRITE_ON)
    result = await call_tool(
        bundle,
        "spendee_create_transaction",
        wallet_id="w_cash",
        amount=-12.5,
        type="expense",
        date="2026-07-30",
    )

    assert result["ok"] is False
    assert result["error"]["type"] == "validation_error"
    assert transport.call_count == 0


async def test_create_transaction_survives_a_thin_acknowledgement():
    bundle, _ = make_bundle(json_handler({"ok": 1}), **WRITE_ON)
    result = await call_tool(
        bundle,
        "spendee_create_transaction",
        wallet_id="w_cash",
        amount=20,
        type="income",
        date="2026-07-30",
    )

    assert result["ok"] is True
    assert result["data"]["amount"] == 20.0
    assert result["data"]["type"] == "income"


async def test_update_requires_at_least_one_field():
    bundle, transport = make_bundle(json_handler({"result": {}}), **WRITE_ON)
    result = await call_tool(
        bundle, "spendee_update_transaction", transaction_id="t_1", wallet_id="w_cash"
    )

    assert result["ok"] is False
    assert result["error"]["type"] == "validation_error"
    assert transport.call_count == 0


async def test_update_amount_without_type_is_rejected():
    bundle, transport = make_bundle(json_handler({"result": {}}), **WRITE_ON)
    result = await call_tool(
        bundle,
        "spendee_update_transaction",
        transaction_id="t_1",
        wallet_id="w_cash",
        amount=5,
    )

    assert result["ok"] is False
    assert "type is required" in result["error"]["message"]
    assert transport.call_count == 0


async def test_delete_requires_explicit_confirmation():
    bundle, transport = make_bundle(json_handler({"result": {}}), **DELETE_ON)

    refused = await call_tool(
        bundle, "spendee_delete_transaction", transaction_id="t_1", wallet_id="w_cash"
    )
    assert refused["ok"] is False
    assert refused["error"]["type"] == "validation_error"
    assert transport.call_count == 0

    accepted = await call_tool(
        bundle,
        "spendee_delete_transaction",
        transaction_id="t_1",
        wallet_id="w_cash",
        confirm=True,
    )
    assert accepted["ok"] is True
    assert accepted["data"] == {"id": "t_1", "wallet_id": "w_cash", "deleted": True}
    assert transport.call_count == 1
    assert transport.path_of() == "/v1.5/wallet-delete-transaction"


# --- upstream ignores filters/order: they are enforced by this server ---------


def _tx(i: int, day: str, category: str = "c_a") -> dict:
    return {
        "id": f"t_{i}",
        "walletId": "w_cash",
        "amount": -1,
        "start_date": f"{day} 10:00:00",
        "categoryId": category,
    }


async def test_date_filter_is_enforced_even_when_upstream_ignores_it():
    """Verified live (2026-08-27): the API returns the full set regardless of
    start_date/end_date. The service must filter locally."""
    payload = {
        "result": {
            "transactions": [
                _tx(1, "2026-02-22"),
                _tx(2, "2026-08-21"),
                _tx(3, "2026-07-30"),
            ]
        }
    }
    bundle, _ = make_bundle(json_handler(payload))
    result = await call_tool(
        bundle, "spendee_list_transactions", wallet_id="w_cash", from_date="2026-08-20"
    )

    assert [item["id"] for item in result["data"]] == ["t_2"]


async def test_transactions_are_sorted_newest_first_and_sliced_locally():
    """Upstream order is arbitrary; limit/offset must apply after sorting."""
    payload = {
        "result": {
            "transactions": [
                _tx(1, "2026-07-28"),
                _tx(2, "2026-04-22"),
                _tx(3, "2026-08-18"),
            ]
        }
    }
    bundle, _ = make_bundle(json_handler(payload))

    first = await call_tool(bundle, "spendee_list_transactions", wallet_id="w_cash", limit=1)
    assert [item["id"] for item in first["data"]] == ["t_3"]

    second = await call_tool(
        bundle, "spendee_list_transactions", wallet_id="w_cash", limit=1, offset=1
    )
    assert [item["id"] for item in second["data"]] == ["t_1"]


async def test_list_pages_through_upstream_until_a_short_page():
    """A full upstream page means more rows exist: the service must keep going,
    or a date filter would silently miss records beyond the first page."""
    full_page = {"result": {"transactions": [_tx(i, "2026-06-01") for i in range(500)]}}
    last_page = {"result": {"transactions": [_tx(900, "2026-08-25")]}}
    bundle, transport = make_bundle(sequence_handler([(200, full_page), (200, last_page)]))

    result = await call_tool(
        bundle, "spendee_list_transactions", wallet_id="w_cash", from_date="2026-08-01"
    )

    assert transport.call_count == 2
    assert transport.body_of(0)["offset"] == 0
    assert transport.body_of(1)["offset"] == 500
    assert [item["id"] for item in result["data"]] == ["t_900"]

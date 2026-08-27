"""Fixture-driven tests of the normalisation layer (integration-like, no network)."""

from __future__ import annotations

import pytest

from spendee_mcp.errors import NotFoundError, SchemaError
from spendee_mcp.services import BudgetService, CategoryService, WalletService
from tests.conftest import call_tool, json_handler, make_bundle, make_client, route_handler


async def test_wallets_normalise_alternative_key_spellings(wallets_payload):
    client, _ = make_client(json_handler(wallets_payload))
    try:
        wallets = await WalletService(client).list_wallets()
    finally:
        await client.aclose()

    # Third fixture record has no id and is dropped rather than failing the call.
    assert [wallet.id for wallet in wallets] == ["w_cash", "w_bank"]

    cash, bank = wallets
    assert (cash.name, cash.currency, float(cash.balance)) == ("Cash", "EUR", 1250.75)
    assert (bank.name, bank.currency, float(bank.balance)) == ("Main Account", "EUR", 8420.10)
    # Epoch seconds and ISO strings both land as aware datetimes.
    assert cash.created_at.tzinfo is not None
    assert bank.created_at.year == 2025


async def test_unrecognisable_wallet_payload_raises_schema_error():
    client, _ = make_client(json_handler({"result": [{"foo": "bar"}, {"baz": 1}]}))
    try:
        with pytest.raises(SchemaError):
            await WalletService(client).list_wallets()
    finally:
        await client.aclose()


async def test_get_wallet_falls_back_to_the_list_endpoint(wallets_payload):
    handler = route_handler(
        {
            "wallet-get": (404, {"message": "no such route"}),
            "wallet-get-all": wallets_payload,
        }
    )
    client, transport = make_client(handler)
    try:
        wallet = await WalletService(client).get_wallet("w_bank")
    finally:
        await client.aclose()

    assert wallet.name == "Main Account"
    assert transport.call_count == 2


async def test_get_wallet_reports_not_found_when_absent(wallets_payload):
    handler = route_handler({"wallet-get": {"result": {}}, "wallet-get-all": wallets_payload})
    client, _ = make_client(handler)
    try:
        with pytest.raises(NotFoundError):
            await WalletService(client).get_wallet("w_missing")
    finally:
        await client.aclose()


async def test_categories_infer_kind_from_mixed_markers(categories_payload):
    client, _ = make_client(json_handler(categories_payload))
    try:
        categories = await CategoryService(client).list_categories("w_cash")
    finally:
        await client.aclose()

    kinds = {category.id: category.kind for category in categories}
    assert kinds == {
        "c_groceries": "expense",
        "c_salary": "income",
        "c_misc": "unknown",
    }
    # Wallet scope is propagated when upstream omits it.
    assert all(category.wallet_id == "w_cash" for category in categories)


async def test_category_kind_filter(categories_payload):
    client, _ = make_client(json_handler(categories_payload))
    try:
        service = CategoryService(client)
        expenses = await service.list_categories(kind="expense")
        with pytest.raises(NotFoundError):
            await service.get_category("c_unknown")
    finally:
        await client.aclose()

    assert [category.id for category in expenses] == ["c_groceries"]


async def test_budgets_normalise_periods_and_id_lists(budgets_payload):
    client, _ = make_client(json_handler(budgets_payload))
    try:
        budgets = await BudgetService(client).list_budgets()
    finally:
        await client.aclose()

    food, travel = budgets
    assert (food.period, float(food.amount), food.category_ids) == (
        "monthly",
        400.0,
        ["c_groceries"],
    )
    assert food.wallet_ids == ["w_cash"]
    assert (travel.id, travel.name, travel.period) == ("b_travel", "Travel", "yearly")
    assert float(travel.amount) == 1200.0
    assert travel.wallet_ids == ["w_bank", "w_cash"]


async def test_budget_wallet_filter_is_applied_client_side(budgets_payload):
    client, _ = make_client(json_handler(budgets_payload))
    try:
        budgets = await BudgetService(client).list_budgets("w_bank")
    finally:
        await client.aclose()

    assert [budget.id for budget in budgets] == ["b_travel"]


async def test_wallet_tools_expose_the_json_envelope(wallets_payload):
    bundle, _ = make_bundle(json_handler(wallets_payload))
    result = await call_tool(bundle, "spendee_list_wallets")

    assert result["ok"] is True
    assert result["meta"] == {
        "source": "spendee",
        "count": 2,
        "capabilities": [
            "wallets:read",
            "categories:read",
            "transactions:read",
            "banks:read",
            "budgets:read",
        ],
    }
    assert result["data"][0]["balance"] == 1250.75


async def test_budget_tools_expose_the_json_envelope(budgets_payload):
    bundle, _ = make_bundle(json_handler(budgets_payload))
    result = await call_tool(bundle, "spendee_list_budgets", wallet_id="w_cash")

    assert result["ok"] is True
    assert [item["id"] for item in result["data"]] == ["b_food", "b_travel"]
    assert result["meta"]["wallet_id"] == "w_cash"

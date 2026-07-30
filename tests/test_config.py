"""Configuration: safe defaults, capability derivation, secret hygiene."""

from __future__ import annotations

import pytest
from pydantic import ValidationError as PydanticValidationError

from spendee_mcp.config import Settings
from tests.conftest import make_settings


def test_defaults_are_read_only():
    settings = Settings(_env_file=None)

    assert settings.enable_write_tools is False
    assert settings.enable_delete_tools is False
    assert settings.enable_budget_tools is True
    assert settings.transport == "stdio"


def test_capabilities_reflect_flags():
    read_only = make_settings()
    assert read_only.capabilities() == [
        "wallets:read",
        "categories:read",
        "transactions:read",
        "budgets:read",
    ]

    full = make_settings(
        SPENDEE_ENABLE_WRITE_TOOLS=True,
        SPENDEE_ENABLE_DELETE_TOOLS=True,
    )
    assert "transactions:write" in full.capabilities()
    assert "transactions:delete" in full.capabilities()
    assert "budgets:write" in full.capabilities()
    assert "budgets:delete" in full.capabilities()


def test_budget_flag_off_removes_every_budget_capability():
    settings = make_settings(
        SPENDEE_ENABLE_BUDGET_TOOLS=False,
        SPENDEE_ENABLE_WRITE_TOOLS=True,
        SPENDEE_ENABLE_DELETE_TOOLS=True,
    )
    assert not [cap for cap in settings.capabilities() if cap.startswith("budgets:")]


def test_auth_headers_use_configured_header_and_scheme():
    settings = make_settings(SPENDEE_AUTH_HEADER="X-Token", SPENDEE_AUTH_SCHEME="")
    assert settings.auth_headers() == {"X-Token": "test-token-abc123"}

    default = make_settings()
    assert default.auth_headers() == {"Authorization": "Bearer test-token-abc123"}


def test_auth_headers_empty_without_token():
    settings = make_settings(SPENDEE_TOKEN="")
    assert settings.has_token is False
    assert settings.auth_headers() == {}


def test_safe_summary_never_contains_the_token():
    settings = make_settings(SPENDEE_TOKEN="super-secret-value")
    summary = settings.safe_summary()

    assert "super-secret-value" not in repr(summary)
    assert summary["token_configured"] is True


def test_token_is_not_exposed_by_repr():
    settings = make_settings(SPENDEE_TOKEN="super-secret-value")
    assert "super-secret-value" not in repr(settings)


def test_base_url_trailing_slash_is_stripped():
    assert make_settings(SPENDEE_BASE_URL="https://api.test.local/").base_url == (
        "https://api.test.local"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"SPENDEE_BASE_URL": "api.spendee.com"},
        {"LOG_LEVEL": "LOUD"},
        {"SPENDEE_TIMEOUT_SECONDS": 0},
        {"SPENDEE_RETRY_ATTEMPTS": 0},
        {"MCP_TRANSPORT": "carrier-pigeon"},
    ],
)
def test_invalid_configuration_is_rejected(overrides):
    with pytest.raises(PydanticValidationError):
        make_settings(**overrides)

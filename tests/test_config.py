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
        "banks:read",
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


def test_client_headers_are_only_sent_when_configured():
    assert make_settings().client_headers() == {}

    configured = make_settings(
        SPENDEE_API_UUID="api-uuid-value",
        SPENDEE_DEVICE_UUID="device-uuid-value",
        SPENDEE_PLATFORM="android",
        SPENDEE_VERSION="4.9.0",
    )
    assert configured.client_headers() == {
        "Api-Uuid": "api-uuid-value",
        "Device-Uuid": "device-uuid-value",
        "Spendee-Platform": "android",
        "Spendee-Version": "4.9.0",
    }


def test_blank_client_headers_are_dropped_not_sent_empty():
    settings = make_settings(SPENDEE_API_UUID="   ", SPENDEE_PLATFORM="", SPENDEE_DEVICE_UUID="d-1")
    assert settings.client_headers() == {"Device-Uuid": "d-1"}
    assert settings.configured_client_headers == ["Device-Uuid"]


def test_safe_summary_reports_client_header_names_not_values():
    settings = make_settings(SPENDEE_API_UUID="secret-api-uuid")
    summary = settings.safe_summary()

    assert summary["client_headers"] == ["Api-Uuid"]
    assert "secret-api-uuid" not in repr(summary)


def test_auth_mode_prefers_firebase_when_both_are_configured():
    assert make_settings().auth_mode == "static_token"
    assert make_settings(SPENDEE_TOKEN="").auth_mode == "none"
    assert make_settings(SPENDEE_EMAIL="a@b.c", SPENDEE_PASSWORD="pw").auth_mode == "firebase"
    # Email without a password is not credentials.
    assert make_settings(SPENDEE_TOKEN="", SPENDEE_EMAIL="a@b.c").auth_mode == "none"


def test_safe_summary_never_contains_the_password():
    settings = make_settings(SPENDEE_EMAIL="a@b.c", SPENDEE_PASSWORD="hunter2-secret")
    summary = settings.safe_summary()

    assert "hunter2-secret" not in repr(summary)
    assert "hunter2-secret" not in repr(settings)
    assert summary["auth_mode"] == "firebase"
    assert summary["login_configured"] is True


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

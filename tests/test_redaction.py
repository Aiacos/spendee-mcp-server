"""Secrets must never survive a trip through the logging pipeline."""

from __future__ import annotations

import pytest

from spendee_mcp.utils.redaction import REDACTED, redact, redaction_processor


@pytest.mark.parametrize(
    "key",
    [
        "Authorization",
        "authorization",
        "SPENDEE_TOKEN",
        "access_token",
        "Cookie",
        "api_key",
        "Api-Uuid",
        "Device-Uuid",
        "SPENDEE_API_UUID",
    ],
)
def test_sensitive_keys_are_masked(key):
    assert redact({key: "super-secret"})[key] == REDACTED


@pytest.mark.parametrize("key", ["uuid", "wallet_uuid", "id"])
def test_record_identifiers_stay_readable(key):
    """Only the credential-like *-uuid headers are masked, not record ids."""
    assert redact({key: "w_cash"})[key] == "w_cash"


def test_nested_structures_are_traversed():
    event = {
        "headers": {"Authorization": "Bearer abc.def.ghi"},
        "items": [{"password": "hunter2"}, {"note": "harmless"}],
    }
    result = redact(event)

    assert result["headers"]["Authorization"] == REDACTED
    assert result["items"][0]["password"] == REDACTED
    assert result["items"][1]["note"] == "harmless"


def test_credential_shaped_strings_are_masked_even_under_a_safe_key():
    event = {"message": "called with Bearer eyJhbGciOiJIUzI1NiJ9.payload.signature"}
    result = redact(event)

    assert "eyJhbGciOiJIUzI1NiJ9" not in result["message"]
    assert REDACTED in result["message"]


def test_processor_is_a_drop_in_for_structlog():
    event = {"event": "spendee_request", "token": "abc123", "status": 200}
    result = redaction_processor(None, "info", event)

    assert result["token"] == REDACTED
    assert result["status"] == 200


def test_recursion_is_bounded():
    deep: dict = {}
    cursor = deep
    for _ in range(20):
        cursor["child"] = {}
        cursor = cursor["child"]

    assert redact(deep)  # does not raise / recurse without limit

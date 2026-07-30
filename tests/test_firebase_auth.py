"""Firebase sign-in: token lifecycle and failure diagnosis."""

from __future__ import annotations

import time

import httpx
import pytest

from spendee_mcp.clients.firebase_auth import FirebaseAuthenticator
from spendee_mcp.errors import AuthenticationError, ConfigurationError
from tests.conftest import RecordingTransport, make_bundle, make_settings

FIREBASE_CONFIG = {"config": {"apiKey": "test-api-key", "projectId": "spendee-app"}}


def firebase_handler(
    *,
    sign_in: tuple[int, dict] | None = None,
    refresh: tuple[int, dict] | None = None,
    auth_uri: tuple[int, dict] | None = None,
):
    """Route the three Firebase calls plus the config discovery."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "firebase-config" in url:
            return httpx.Response(200, json=FIREBASE_CONFIG)
        if "signInWithPassword" in url:
            status, payload = sign_in or (
                200,
                {
                    "idToken": "id-token-1",
                    "refreshToken": "refresh-token-1",
                    "expiresIn": "3600",
                    "localId": "user-1",
                },
            )
            return httpx.Response(status, json=payload)
        if "securetoken" in url or "/token" in url:
            status, payload = refresh or (
                200,
                {
                    "id_token": "id-token-2",
                    "refresh_token": "refresh-token-2",
                    "expires_in": "3600",
                },
            )
            return httpx.Response(status, json=payload)
        if "createAuthUri" in url:
            status, payload = auth_uri or (200, {"registered": True, "signinMethods": ["password"]})
            return httpx.Response(status, json=payload)
        return httpx.Response(404, json={"error": {"message": "unmapped"}})

    return handler


def make_auth(handler, **kwargs) -> tuple[FirebaseAuthenticator, RecordingTransport]:
    transport = RecordingTransport(handler)
    auth = FirebaseAuthenticator(
        email="user@example.com",
        password="pw",
        transport=transport,
        **kwargs,
    )
    return auth, transport


async def test_sign_in_discovers_the_api_key_and_returns_a_token():
    auth, transport = make_auth(firebase_handler())

    assert await auth.id_token() == "id-token-1"
    # config discovery + sign-in
    assert transport.call_count == 2
    assert "firebase-config" in str(transport.requests[0].url)
    assert transport.requests[1].url.params["key"] == "test-api-key"


async def test_an_explicit_api_key_skips_discovery():
    auth, transport = make_auth(firebase_handler(), api_key="explicit-key")

    await auth.id_token()

    assert transport.call_count == 1
    assert transport.requests[0].url.params["key"] == "explicit-key"


async def test_a_fresh_token_is_reused_without_another_round_trip():
    auth, transport = make_auth(firebase_handler(), api_key="k")

    assert await auth.id_token() == "id-token-1"
    assert await auth.id_token() == "id-token-1"
    assert transport.call_count == 1


async def test_an_expiring_token_is_refreshed_not_re_signed_in():
    auth, transport = make_auth(firebase_handler(), api_key="k")
    await auth.id_token()
    # Expire it: the refresh margin means "about to expire" counts as stale.
    auth._session.expires_at = time.time() + 5

    assert await auth.id_token() == "id-token-2"
    assert "securetoken" in str(transport.requests[-1].url)


async def test_a_revoked_refresh_token_falls_back_to_a_full_sign_in():
    handler = firebase_handler(
        refresh=(400, {"error": {"message": "TOKEN_EXPIRED"}}),
    )
    auth, transport = make_auth(handler, api_key="k")
    await auth.id_token()
    auth._session.expires_at = time.time() + 5

    assert await auth.id_token() == "id-token-1"
    assert "signInWithPassword" in str(transport.requests[-1].url)


async def test_concurrent_callers_trigger_a_single_sign_in():
    import asyncio

    auth, transport = make_auth(firebase_handler(), api_key="k")
    tokens = await asyncio.gather(*(auth.id_token() for _ in range(5)))

    assert tokens == ["id-token-1"] * 5
    assert transport.call_count == 1


async def test_a_social_only_account_is_named_as_such():
    """The exact case of an account created with 'Sign in with Google'."""
    handler = firebase_handler(
        sign_in=(400, {"error": {"message": "EMAIL_NOT_FOUND"}}),
        auth_uri=(200, {"registered": True, "signinMethods": ["google.com"]}),
    )
    auth, _ = make_auth(handler, api_key="k")

    with pytest.raises(AuthenticationError) as excinfo:
        await auth.id_token()

    assert "google.com" in excinfo.value.message
    assert "has no password" in excinfo.value.message
    assert excinfo.value.details["sign_in_methods"] == ["google.com"]


async def test_a_wrong_password_is_not_blamed_on_the_provider():
    handler = firebase_handler(
        sign_in=(400, {"error": {"message": "INVALID_PASSWORD"}}),
        auth_uri=(200, {"registered": True, "signinMethods": ["password"]}),
    )
    auth, _ = make_auth(handler, api_key="k")

    with pytest.raises(AuthenticationError) as excinfo:
        await auth.id_token()

    assert "Check SPENDEE_PASSWORD" in excinfo.value.message


async def test_password_sign_in_disabled_is_reported_distinctly():
    handler = firebase_handler(sign_in=(400, {"error": {"message": "OPERATION_NOT_ALLOWED"}}))
    auth, _ = make_auth(handler, api_key="k")

    with pytest.raises(AuthenticationError) as excinfo:
        await auth.id_token()

    assert "disabled for this project" in excinfo.value.message


async def test_undiscoverable_api_key_is_a_configuration_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"config": {}})

    auth, _ = make_auth(handler)

    with pytest.raises(ConfigurationError) as excinfo:
        await auth.id_token()

    assert "SPENDEE_FIREBASE_API_KEY" in excinfo.value.message


async def test_the_server_uses_the_minted_token_as_the_bearer(wallets_payload):
    """End to end: sign-in feeds the Authorization header of the Spendee call."""
    from tests.conftest import json_handler

    spendee_transport = RecordingTransport(json_handler(wallets_payload))
    auth_transport = RecordingTransport(firebase_handler())
    settings = make_settings(
        SPENDEE_TOKEN="",
        SPENDEE_EMAIL="user@example.com",
        SPENDEE_PASSWORD="pw",
        SPENDEE_FIREBASE_API_KEY="k",
    )
    from spendee_mcp.clients.spendee_client import SpendeeClient

    client = SpendeeClient(settings, transport=spendee_transport, auth_transport=auth_transport)
    try:
        await client.list_wallets()
    finally:
        await client.aclose()

    assert spendee_transport.requests[0].headers["Authorization"] == "Bearer id-token-1"


async def test_refresh_token_only_never_signs_in():
    """The social-login path: a refresh token, no password, no sign-in call."""
    auth, transport = make_auth(firebase_handler(), api_key="k", refresh_token="rt-captured")
    # No email/password: sign-in is impossible and must not be attempted.
    auth._email = None
    auth._password = None

    assert await auth.id_token() == "id-token-2"  # came from the refresh route
    urls = [str(r.url) for r in transport.requests]
    assert any("securetoken" in u or "/token" in u for u in urls)
    assert not any("signInWithPassword" in u for u in urls)


async def test_refresh_token_only_and_revoked_gives_actionable_error():
    handler = firebase_handler(refresh=(400, {"error": {"message": "TOKEN_EXPIRED"}}))
    auth, _ = make_auth(handler, api_key="k", refresh_token="rt-stale")
    auth._email = None
    auth._password = None

    with pytest.raises(AuthenticationError) as excinfo:
        await auth.id_token()

    assert "SPENDEE_REFRESH_TOKEN" in excinfo.value.message
    assert "re-capture" in excinfo.value.message.lower()


def test_authenticator_requires_some_credential():
    with pytest.raises(ConfigurationError):
        FirebaseAuthenticator(api_key="k")


async def test_server_authenticates_from_a_refresh_token(wallets_payload):
    """End to end with the exact shape of a Google-login account: refresh only."""
    from tests.conftest import json_handler

    spendee_transport = RecordingTransport(json_handler(wallets_payload))
    auth_transport = RecordingTransport(firebase_handler())
    settings = make_settings(
        SPENDEE_TOKEN="",
        SPENDEE_REFRESH_TOKEN="rt-captured",
        SPENDEE_FIREBASE_API_KEY="k",
    )
    from spendee_mcp.clients.spendee_client import SpendeeClient

    assert settings.auth_mode == "firebase"
    client = SpendeeClient(settings, transport=spendee_transport, auth_transport=auth_transport)
    try:
        await client.list_wallets()
    finally:
        await client.aclose()

    assert spendee_transport.requests[0].headers["Authorization"] == "Bearer id-token-2"


async def test_refresh_token_mode_satisfies_the_credential_guard():
    bundle, _ = make_bundle(SPENDEE_TOKEN="", SPENDEE_REFRESH_TOKEN="rt")

    assert bundle.settings.auth_mode == "firebase"
    assert bundle.settings.is_authenticated is True
    bundle.context.require_auth()


async def test_firebase_mode_satisfies_the_credential_guard():
    bundle, _ = make_bundle(
        SPENDEE_TOKEN="", SPENDEE_EMAIL="user@example.com", SPENDEE_PASSWORD="pw"
    )

    assert bundle.settings.auth_mode == "firebase"
    assert bundle.settings.is_authenticated is True
    # Must not raise: credentials are present, just not as a static token.
    bundle.context.require_auth()

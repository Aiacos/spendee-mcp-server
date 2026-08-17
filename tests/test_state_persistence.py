"""Persistence: what has to survive a restart for authentication to feel permanent.

Three separate mechanisms are covered here, because "my connection expired" can
mean any of them:

* the Firebase refresh token Google rotates behind our back;
* a token Spendee rejects before this process thinks it expired;
* the OAuth authorization of this server's own HTTP endpoint.
"""

from __future__ import annotations

import json
import stat
import time

import httpx
import pytest

from spendee_mcp.clients.firebase_auth import FirebaseAuthenticator
from spendee_mcp.clients.spendee_client import SpendeeClient
from spendee_mcp.errors import AuthenticationError
from spendee_mcp.utils.state import StateStore, build_state_store
from tests.conftest import RecordingTransport, json_handler, make_settings
from tests.test_firebase_auth import FIREBASE_CONFIG

FORBIDDEN = {
    "status": "ERROR",
    "error": {"code": 15, "message": "Not permitted"},
    "service": "api.forbidden",
    "result": None,
}


# --- StateStore ------------------------------------------------------------


def test_a_store_without_a_directory_is_a_working_no_op():
    store = build_state_store(None, "x.json", label="test")

    assert store.enabled is False
    store.save({"refresh_token": "rt"})  # must not raise
    assert store.load() == {}


def test_saved_state_round_trips_and_stays_private(tmp_path):
    store = build_state_store(str(tmp_path / "state"), "x.json", label="test")

    store.save({"refresh_token": "rt-1"})

    assert store.load() == {"refresh_token": "rt-1"}
    mode = stat.S_IMODE(store.path.stat().st_mode)
    assert mode == 0o600, f"credentials must not be world-readable, got {oct(mode)}"
    # The temp file used for the atomic replace must not be left behind.
    assert [p.name for p in (tmp_path / "state").iterdir()] == ["x.json"]


def test_a_corrupt_state_file_is_ignored_rather_than_fatal(tmp_path):
    store = build_state_store(str(tmp_path), "x.json", label="test")
    (tmp_path / "x.json").write_text("{not json", encoding="utf-8")

    assert store.load() == {}


def test_an_unwritable_location_never_raises(tmp_path):
    # A file where the directory should be: mkdir fails with an OSError, which
    # is exactly what a read-only Docker volume produces.
    blocker = tmp_path / "blocker"
    blocker.write_text("", encoding="utf-8")
    store = StateStore(blocker / "sub" / "x.json", label="test")

    store.save({"refresh_token": "rt"})  # must not raise

    assert store.load() == {}


# --- Firebase refresh-token rotation ---------------------------------------


def rotating_firebase_handler(sent: list[str], *, reject: set[str] | None = None):
    """Firebase mock that rotates the refresh token and records what it was sent."""
    rejected = reject or set()
    counter = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "firebase-config" in url:
            return httpx.Response(200, json=FIREBASE_CONFIG)
        if "securetoken" in url or "/token" in url:
            supplied = httpx.QueryParams(request.content.decode()).get("refresh_token", "")
            sent.append(supplied)
            if supplied in rejected:
                return httpx.Response(400, json={"error": {"message": "TOKEN_EXPIRED"}})
            counter["n"] += 1
            return httpx.Response(
                200,
                json={
                    "id_token": f"id-token-{counter['n']}",
                    "refresh_token": f"rt-rotated-{counter['n']}",
                    "expires_in": "3600",
                },
            )
        return httpx.Response(404, json={"error": {"message": "unmapped"}})

    return handler


async def test_a_rotated_refresh_token_is_written_to_disk(tmp_path):
    sent: list[str] = []
    store = build_state_store(str(tmp_path), "firebase_session.json", label="firebase")
    auth = FirebaseAuthenticator(
        refresh_token="rt-captured",
        api_key="k",
        transport=RecordingTransport(rotating_firebase_handler(sent)),
        token_store=store,
    )

    assert await auth.id_token() == "id-token-1"

    assert sent == ["rt-captured"]
    assert store.load() == {"refresh_token": "rt-rotated-1"}


async def test_a_restart_resumes_from_the_rotated_token_not_the_captured_one(tmp_path):
    """The whole point: the captured env value ages, the persisted one does not."""
    store = build_state_store(str(tmp_path), "firebase_session.json", label="firebase")
    store.save({"refresh_token": "rt-rotated-1"})
    sent: list[str] = []
    auth = FirebaseAuthenticator(
        refresh_token="rt-captured",
        api_key="k",
        transport=RecordingTransport(rotating_firebase_handler(sent)),
        token_store=store,
    )

    await auth.id_token()

    assert sent == ["rt-rotated-1"]


async def test_a_rejected_persisted_token_falls_back_to_the_configured_one(tmp_path):
    """Pasting a freshly captured SPENDEE_REFRESH_TOKEN must be enough to recover."""
    store = build_state_store(str(tmp_path), "firebase_session.json", label="firebase")
    store.save({"refresh_token": "rt-revoked"})
    sent: list[str] = []
    auth = FirebaseAuthenticator(
        refresh_token="rt-freshly-captured",
        api_key="k",
        transport=RecordingTransport(
            rotating_firebase_handler(sent, reject={"rt-revoked"}),
        ),
        token_store=store,
    )

    assert await auth.id_token() == "id-token-1"

    assert sent == ["rt-revoked", "rt-freshly-captured"]
    # The state file is repaired, so the next restart skips the dead token.
    assert store.load() == {"refresh_token": "rt-rotated-1"}


async def test_an_invalidated_session_keeps_its_rotated_token_without_a_store():
    """Persistence is optional; losing the rotated token in memory is not."""
    sent: list[str] = []
    auth = FirebaseAuthenticator(
        refresh_token="rt-captured",
        api_key="k",
        transport=RecordingTransport(rotating_firebase_handler(sent)),
    )
    await auth.id_token()

    auth.invalidate()
    assert await auth.id_token() == "id-token-2"

    assert sent == ["rt-captured", "rt-rotated-1"]


# --- re-authentication on a rejected token ---------------------------------


def wallets_then_forbidden_first(wallets_payload):
    """Answer the first Spendee call with api.forbidden, then succeed."""
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=FORBIDDEN if calls["n"] == 1 else wallets_payload)

    return handler


async def test_a_token_rejected_by_spendee_is_reminted_and_the_call_retried(wallets_payload):
    sent: list[str] = []
    spendee_transport = RecordingTransport(wallets_then_forbidden_first(wallets_payload))
    settings = make_settings(
        SPENDEE_TOKEN="",
        SPENDEE_REFRESH_TOKEN="rt-captured",
        SPENDEE_FIREBASE_API_KEY="k",
    )
    client = SpendeeClient(
        settings,
        transport=spendee_transport,
        auth_transport=RecordingTransport(rotating_firebase_handler(sent)),
    )
    try:
        await client.list_wallets()
    finally:
        await client.aclose()

    assert spendee_transport.call_count == 2
    first, second = (r.headers["Authorization"] for r in spendee_transport.requests)
    assert first == "Bearer id-token-1"
    # A different token, not the same request replayed.
    assert second == "Bearer id-token-2"


async def test_a_static_token_is_not_retried_because_nothing_can_change_it(wallets_payload):
    spendee_transport = RecordingTransport(wallets_then_forbidden_first(wallets_payload))
    settings = make_settings(SPENDEE_TOKEN="static-token")
    client = SpendeeClient(settings, transport=spendee_transport)
    try:
        with pytest.raises(AuthenticationError):
            await client.list_wallets()
    finally:
        await client.aclose()

    assert spendee_transport.call_count == 1


async def test_a_persistently_rejected_token_still_fails_fast(wallets_payload):
    sent: list[str] = []
    spendee_transport = RecordingTransport(json_handler(FORBIDDEN))
    settings = make_settings(
        SPENDEE_TOKEN="",
        SPENDEE_REFRESH_TOKEN="rt-captured",
        SPENDEE_FIREBASE_API_KEY="k",
    )
    client = SpendeeClient(
        settings,
        transport=spendee_transport,
        auth_transport=RecordingTransport(rotating_firebase_handler(sent)),
    )
    try:
        with pytest.raises(AuthenticationError):
            await client.list_wallets()
    finally:
        await client.aclose()

    # Exactly one extra attempt: re-authentication is offered once per request.
    assert spendee_transport.call_count == 2


# --- OAuth state across a restart ------------------------------------------


async def test_an_oauth_authorization_survives_a_restart(tmp_path):
    """A connector must not be sent back to the login page by a container restart."""
    from spendee_mcp.server import build_oauth_provider
    from tests.test_oauth import (
        PASSWORD,
        REDIRECT_URI,
        app_client,
        oauth_settings,
        pkce_pair,
        register_client,
    )

    settings = oauth_settings(SPENDEE_STATE_DIR=str(tmp_path))

    async with app_client(settings) as client:
        client_id = await register_client(client)
        verifier, challenge = pkce_pair()
        r = await client.get(
            "/authorize",
            params={
                "client_id": client_id,
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "xyz",
            },
        )
        pending = r.headers["location"].split("pending=")[1]
        r = await client.post("/login", data={"pending": pending, "password": PASSWORD})
        code = httpx.URL(r.headers["location"]).params["code"]
        r = await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI,
                "client_id": client_id,
                "code_verifier": verifier,
            },
        )
        access_token = r.json()["access_token"]

    # "Restart": a brand-new provider reading the same state directory.
    restarted = build_oauth_provider(settings)
    assert restarted is not None
    assert client_id in restarted.clients
    assert await restarted.verify_token(access_token) is not None


async def test_a_restarted_server_still_answers_an_authenticated_call(tmp_path):
    """End to end through the ASGI app, not just the provider's own dicts."""
    from tests.test_oauth import (
        PASSWORD,
        REDIRECT_URI,
        app_client,
        oauth_settings,
        pkce_pair,
        register_client,
    )

    settings = oauth_settings(SPENDEE_STATE_DIR=str(tmp_path))
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "x", "version": "1"},
        },
    }

    async with app_client(settings) as client:
        client_id = await register_client(client)
        verifier, challenge = pkce_pair()
        r = await client.get(
            "/authorize",
            params={
                "client_id": client_id,
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "xyz",
            },
        )
        pending = r.headers["location"].split("pending=")[1]
        r = await client.post("/login", data={"pending": pending, "password": PASSWORD})
        code = httpx.URL(r.headers["location"]).params["code"]
        r = await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI,
                "client_id": client_id,
                "code_verifier": verifier,
            },
        )
        access_token = r.json()["access_token"]

    async with app_client(settings) as restarted:
        r = await restarted.post(
            "/mcp",
            json=initialize,
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {access_token}",
            },
        )
        assert r.status_code == 200


def test_expired_access_tokens_are_dropped_on_restore(tmp_path):
    from spendee_mcp.server import build_oauth_provider
    from tests.test_oauth import oauth_settings

    state = tmp_path / "oauth_state.json"
    state.write_text(
        json.dumps(
            {
                "version": 1,
                "clients": [],
                "access_tokens": [
                    {
                        "token": "dead",
                        "client_id": "c",
                        "scopes": [],
                        "expires_at": int(time.time()) - 60,
                    },
                    {"token": "alive", "client_id": "c", "scopes": [], "expires_at": None},
                ],
                "refresh_tokens": [],
                "pairs": {},
            }
        ),
        encoding="utf-8",
    )

    provider = build_oauth_provider(oauth_settings(SPENDEE_STATE_DIR=str(tmp_path)))

    assert provider is not None
    assert set(provider.access_tokens) == {"alive"}


def test_nothing_is_written_when_no_state_dir_is_configured(tmp_path):
    from spendee_mcp.server import build_oauth_provider
    from tests.test_oauth import oauth_settings

    provider = build_oauth_provider(oauth_settings())

    assert provider is not None
    provider._persist()
    assert list(tmp_path.iterdir()) == []

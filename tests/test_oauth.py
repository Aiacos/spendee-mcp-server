"""OAuth 2.1 gate: the login step must actually gate, not just look like it does.

These tests drive the real Starlette app produced by ``build_server`` through
``httpx.ASGITransport`` — no sockets, no subprocess — covering the same steps a
Claude.ai custom connector performs: discovery, dynamic client registration,
PKCE authorize, login, token exchange, and an authenticated tool call.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import secrets

import httpx
import pytest

from spendee_mcp.server import build_oauth_provider, build_server
from tests.conftest import json_handler, make_settings

PASSWORD = "correct-horse-battery-staple"
PUBLIC_URL = "https://mcp.example.test"
REDIRECT_URI = "https://claude.ai/api/mcp/auth_callback"


def oauth_settings(**overrides):
    values = {
        "MCP_TRANSPORT": "http",
        "SPENDEE_MCP_ENABLE_OAUTH": True,
        "SPENDEE_MCP_OAUTH_PASSWORD": PASSWORD,
        "SPENDEE_MCP_PUBLIC_URL": PUBLIC_URL,
    }
    values.update(overrides)
    return make_settings(**values)


@contextlib.asynccontextmanager
async def app_client(settings):
    """A client bound to the real ASGI app, with FastMCP's lifespan actually run.

    The streamable-HTTP transport needs its session-manager task group started
    (normally done by ``mcp.run()``); ``ASGITransport`` alone never triggers
    startup, so tests hit "task group not initialized" without this.
    """
    bundle = build_server(
        settings, http_transport=httpx.MockTransport(json_handler({"result": []}))
    )
    app = bundle.mcp.http_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url=PUBLIC_URL, follow_redirects=False
        ) as client:
            yield client


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:64]
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    return verifier, challenge


async def register_client(client: httpx.AsyncClient) -> str:
    r = await client.post(
        "/register",
        json={
            "client_name": "test client",
            "redirect_uris": [REDIRECT_URI],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


# --- construction / config -------------------------------------------------


def test_oauth_disabled_by_default():
    assert build_oauth_provider(make_settings()) is None


def test_enabling_oauth_without_password_is_rejected():
    with pytest.raises(Exception, match="SPENDEE_MCP_OAUTH_PASSWORD"):
        make_settings(
            MCP_TRANSPORT="http", SPENDEE_MCP_ENABLE_OAUTH=True, SPENDEE_MCP_PUBLIC_URL=PUBLIC_URL
        )


def test_enabling_oauth_with_a_short_password_is_rejected():
    with pytest.raises(Exception, match="SPENDEE_MCP_OAUTH_PASSWORD"):
        oauth_settings(SPENDEE_MCP_OAUTH_PASSWORD="short")


def test_enabling_oauth_without_public_url_is_rejected():
    with pytest.raises(Exception, match="SPENDEE_MCP_PUBLIC_URL"):
        make_settings(
            MCP_TRANSPORT="http", SPENDEE_MCP_ENABLE_OAUTH=True, SPENDEE_MCP_OAUTH_PASSWORD=PASSWORD
        )


def test_enabling_oauth_with_a_plain_http_public_url_is_rejected():
    with pytest.raises(Exception, match="https"):
        oauth_settings(SPENDEE_MCP_PUBLIC_URL="http://mcp.example.test")


def test_loopback_http_is_the_one_accepted_exception():
    # RFC 8252 §8.3: loopback is exempt from the https requirement. This is
    # what lets the test suite exercise the flow without a real certificate.
    settings = oauth_settings(SPENDEE_MCP_PUBLIC_URL="http://127.0.0.1:9999")
    assert settings.enable_oauth is True


def test_oauth_is_rejected_under_stdio_transport():
    with pytest.raises(Exception, match="stdio"):
        oauth_settings(MCP_TRANSPORT="stdio")


# --- full protocol flow ------------------------------------------------


async def test_discovery_metadata_matches_the_public_url():
    async with app_client(oauth_settings()) as client:
        r = await client.get("/.well-known/oauth-authorization-server")
        assert r.status_code == 200
        meta = r.json()
        assert meta["authorization_endpoint"] == f"{PUBLIC_URL}/authorize"
        assert meta["token_endpoint"] == f"{PUBLIC_URL}/token"
        assert meta["registration_endpoint"] == f"{PUBLIC_URL}/register"


async def test_unauthenticated_mcp_call_is_rejected_with_a_bearer_challenge():
    async with app_client(oauth_settings()) as client:
        r = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "x", "version": "1"},
                },
            },
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert r.status_code == 401
        assert "resource_metadata" in r.headers.get("www-authenticate", "")


async def test_authorize_without_credentials_defers_to_the_login_page():
    async with app_client(oauth_settings()) as client:
        client_id = await register_client(client)
        _, challenge = pkce_pair()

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

        # No code is issued yet — the redirect must go to our own login page,
        # never straight to redirect_uri with a code attached.
        assert r.status_code in (302, 307)
        location = r.headers["location"]
        assert location.startswith("/login?pending=")
        assert "code=" not in location


async def test_wrong_password_is_rejected_and_issues_no_code():
    async with app_client(oauth_settings()) as client:
        client_id = await register_client(client)
        _, challenge = pkce_pair()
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

        r = await client.post("/login", data={"pending": pending, "password": "wrong"})

        assert r.status_code == 401
        assert "Incorrect password" in r.text
        assert "location" not in r.headers


async def test_correct_password_completes_the_full_token_exchange():
    async with app_client(oauth_settings()) as client:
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
        assert r.status_code == 302
        redirect = httpx.URL(r.headers["location"])
        assert redirect.copy_with(query=None) == httpx.URL(REDIRECT_URI)
        assert redirect.params["state"] == "xyz"
        code = redirect.params["code"]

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
        assert r.status_code == 200
        access_token = r.json()["access_token"]

        r = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "x", "version": "1"},
                },
            },
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {access_token}",
            },
        )
        assert r.status_code == 200


async def test_a_pending_authorization_cannot_be_replayed():
    """The pending id is one-shot: reusing it after success must fail."""
    async with app_client(oauth_settings()) as client:
        client_id = await register_client(client)
        _, challenge = pkce_pair()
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

        first = await client.post("/login", data={"pending": pending, "password": PASSWORD})
        assert first.status_code == 302

        second = await client.post("/login", data={"pending": pending, "password": PASSWORD})
        assert second.status_code == 400


STATIC_ID = "spendee-mcp-client"
STATIC_SECRET = "static-client-secret-value"


def static_settings(**overrides):
    return oauth_settings(
        SPENDEE_MCP_OAUTH_CLIENT_ID=STATIC_ID,
        SPENDEE_MCP_OAUTH_CLIENT_SECRET=STATIC_SECRET,
        **overrides,
    )


def test_static_client_is_optional():
    """Not configuring one must leave dynamic registration as the only path."""
    provider = build_oauth_provider(oauth_settings())
    assert provider is not None
    assert provider.clients == {}


def test_static_client_is_registered_at_startup():
    provider = build_oauth_provider(static_settings())
    assert provider is not None
    client = provider.clients[STATIC_ID]
    assert client.client_secret == STATIC_SECRET
    assert str(REDIRECT_URI) in [str(u) for u in client.redirect_uris]


async def test_static_client_completes_the_flow_without_registering():
    """The whole point: a client that never calls /register can still connect."""
    async with app_client(static_settings()) as client:
        verifier, challenge = pkce_pair()
        r = await client.get(
            "/authorize",
            params={
                "client_id": STATIC_ID,
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "xyz",
            },
        )
        assert r.status_code in (302, 307)
        pending = r.headers["location"].split("pending=")[1]

        r = await client.post("/login", data={"pending": pending, "password": PASSWORD})
        assert r.status_code == 302
        code = httpx.URL(r.headers["location"]).params["code"]

        r = await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI,
                "client_id": STATIC_ID,
                "client_secret": STATIC_SECRET,
                "code_verifier": verifier,
            },
        )
        assert r.status_code == 200, r.text
        access_token = r.json()["access_token"]

        r = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "x", "version": "1"},
                },
            },
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {access_token}",
            },
        )
        assert r.status_code == 200


async def test_static_client_still_needs_the_password():
    """A leaked client id/secret alone must not be enough to get a token."""
    async with app_client(static_settings()) as client:
        _, challenge = pkce_pair()
        r = await client.get(
            "/authorize",
            params={
                "client_id": STATIC_ID,
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "xyz",
            },
        )
        pending = r.headers["location"].split("pending=")[1]
        r = await client.post("/login", data={"pending": pending, "password": "wrong"})
        assert r.status_code == 401
        assert "location" not in r.headers


async def test_an_unregistered_client_is_rejected_at_authorize():
    async with app_client(oauth_settings()) as client:
        _, challenge = pkce_pair()
        r = await client.get(
            "/authorize",
            params={
                "client_id": "never-registered",
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "xyz",
            },
        )
        assert r.status_code >= 400


async def _login_and_exchange(client: httpx.AsyncClient, client_id: str) -> dict:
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
    assert r.status_code == 200, r.text
    return r.json()


def _mcp_initialize(client: httpx.AsyncClient, access_token: str):
    return client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "x", "version": "1"},
            },
        },
        headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {access_token}",
        },
    )


async def test_a_late_request_with_an_expired_access_token_does_not_kill_the_refresh_token(
    monkeypatch,
):
    """Regression: the 2026-09-12 logout.

    Claude.ai normally refreshes before the hour is up. The one time it sent a
    request with an access token that had *just* expired, the parent provider
    revoked the paired refresh token as a side effect, so the refresh that
    followed failed and the connector demanded a fresh login. An expired access
    token must cost exactly one 401 and nothing else.
    """
    settings = oauth_settings()
    async with app_client(settings) as client:
        client_id = await register_client(client)
        tokens = await _login_and_exchange(client, client_id)
        access_token, refresh_token = tokens["access_token"], tokens["refresh_token"]

        # Fast-forward past the access token's lifetime, then act like a client
        # that did not notice yet.
        import time as _time

        real_time = _time.time
        monkeypatch.setattr(
            "fastmcp.server.auth.providers.in_memory.time.time",
            lambda: real_time() + 2 * 60 * 60,
        )
        monkeypatch.setattr(
            "spendee_mcp.auth.oauth.time.time", lambda: real_time() + 2 * 60 * 60
        )
        r = await _mcp_initialize(client, access_token)
        assert r.status_code == 401

        # The refresh must still work — that is the whole point.
        r = await client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
            },
        )
        assert r.status_code == 200, r.text
        renewed = r.json()
        assert renewed["refresh_token"] != refresh_token  # rotation still happens

        r = await _mcp_initialize(client, renewed["access_token"])
        assert r.status_code == 200

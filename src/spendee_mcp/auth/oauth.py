"""A minimal, self-hosted OAuth 2.1 authorization server.

Why this exists: MCP clients that support "custom connectors" (Claude.ai in
particular) require the remote server to implement OAuth 2.1 before they will
register it at all — a bare, unauthenticated HTTP endpoint is rejected outright,
independent of TLS. Spendee has no OAuth application registry a personal
project could enrol in, so there is no third-party identity provider to
delegate to (unlike, say, a Google Workspace MCP server, which really can hand
the user off to accounts.google.com).

The only thing this provider protects is **issuing an authorization code**:
that step is gated behind a single shared secret (``SPENDEE_MCP_OAUTH_PASSWORD``)
entered once on a login page served by this same process. Every other OAuth
mechanic — dynamic client registration, PKCE, token exchange, refresh,
revocation — is inherited unmodified from FastMCP's ``InMemoryOAuthProvider``,
which already implements the OAuth 2.1 wire protocol correctly; reinventing
that part would only add bugs.

This is explicitly a *single-operator* design: one password, no per-client
accounts, no audit trail beyond the process log. That matches the deployment
it is built for (a personal Spendee account, one person authorizing their own
MCP client) and should not be mistaken for multi-tenant auth.

The parent keeps registered clients and issued tokens in plain dicts, so every
restart — an image update, a host reboot — used to log the connector out. When a
:class:`~..utils.state.StateStore` is supplied, that state is mirrored to disk
after each mutation and restored at startup, which is what makes an authorized
connection outlive the process. Authorization codes are deliberately *not*
persisted: they live five minutes and only exist mid-flow.
"""

from __future__ import annotations

import html
import secrets
import time
from dataclasses import dataclass

from fastmcp import FastMCP
from fastmcp.server.auth.providers.in_memory import InMemoryOAuthProvider
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from ..logging_config import get_logger
from ..utils.state import StateStore

logger = get_logger(__name__)

#: How long a login link stays valid before the client must restart the flow.
_PENDING_TTL_SECONDS = 5 * 60
#: How long an issued authorization code stays valid (RFC 6749 recommends short-lived).
_AUTH_CODE_EXPIRY_SECONDS = 5 * 60


@dataclass
class _PendingAuthorization:
    client: OAuthClientInformationFull
    params: AuthorizationParams
    expires_at: float


class SharedSecretOAuthProvider(InMemoryOAuthProvider):
    """OAuth 2.1 authorization server gated by one shared secret.

    Args:
        base_url: the externally-visible URL clients reach this server at.
            Must match reality — it is embedded in the OAuth discovery
            metadata (``/.well-known/oauth-authorization-server``), and a
            mismatch here is the single most common reason a connector's
            authorization flow fails silently.
        password: the shared secret checked on the login page. Compared with
            :func:`secrets.compare_digest` to avoid timing side-channels.
        login_path: where the login form is mounted; call
            :meth:`register_routes` to actually wire it into the FastMCP app.
    """

    def __init__(
        self,
        *,
        base_url: str,
        password: str,
        login_path: str = "/login",
        static_client_id: str | None = None,
        static_client_secret: str | None = None,
        static_redirect_uris: list[str] | None = None,
        state_store: StateStore | None = None,
        **kwargs: object,
    ) -> None:
        super().__init__(base_url=base_url, **kwargs)  # type: ignore[arg-type]
        self._password = password
        self.login_path = login_path
        self._pending: dict[str, _PendingAuthorization] = {}
        self._store = state_store or StateStore(None, label="oauth")
        self._restore()
        # Registered last: the configured static client wins over a stale copy
        # of itself restored from disk.
        if static_client_id and static_client_secret:
            self._register_static_client(
                static_client_id, static_client_secret, static_redirect_uris or []
            )

    def _register_static_client(
        self, client_id: str, client_secret: str, redirect_uris: list[str]
    ) -> None:
        """Pre-register one client so a caller can skip dynamic registration.

        Some clients fail at RFC 7591 dynamic registration and instead expect
        the operator to paste a client id/secret they were given out of band.
        This makes that path work without disabling dynamic registration for
        everyone else.
        """
        self.clients[client_id] = OAuthClientInformationFull(
            client_id=client_id,
            client_secret=client_secret,
            redirect_uris=redirect_uris,  # type: ignore[arg-type]
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            # Both are accepted: clients differ on whether they send the secret
            # in a Basic header, in the body, or (with PKCE) not at all.
            token_endpoint_auth_method="client_secret_post",
            client_name="Preconfigured client",
        )
        logger.info(
            "oauth_static_client_registered",
            client_id=client_id,
            redirect_uris=redirect_uris,
        )

    # -- persistence ---------------------------------------------------------
    def _restore(self) -> None:
        """Reload clients and tokens written by a previous run.

        Every entry is validated individually and a bad one is dropped: a state
        file written by another version of the models must degrade to "log in
        again", never to a server that refuses to start.
        """
        if not self._store.enabled:
            return
        data = self._store.load()
        if not data:
            return
        now = time.time()
        restored = {"clients": 0, "access_tokens": 0, "refresh_tokens": 0}

        for raw in data.get("clients") or []:
            try:
                client = OAuthClientInformationFull.model_validate(raw)
            except ValueError:
                continue
            if client.client_id:
                self.clients[client.client_id] = client
                restored["clients"] += 1

        for raw in data.get("access_tokens") or []:
            try:
                token = AccessToken.model_validate(raw)
            except ValueError:
                continue
            if token.expires_at is not None and token.expires_at < now:
                continue  # already dead; nothing to gain by keeping it
            self.access_tokens[token.token] = token
            restored["access_tokens"] += 1

        for raw in data.get("refresh_tokens") or []:
            try:
                token = RefreshToken.model_validate(raw)
            except ValueError:
                continue
            if token.expires_at is not None and token.expires_at < now:
                continue
            self.refresh_tokens[token.token] = token
            restored["refresh_tokens"] += 1

        # Pairings are only meaningful while both halves survived the pruning.
        for access, refresh in (data.get("pairs") or {}).items():
            if access in self.access_tokens and refresh in self.refresh_tokens:
                self._access_to_refresh_map[access] = refresh
                self._refresh_to_access_map[refresh] = access

        logger.info("oauth_state_restored", **restored)

    def _persist(self) -> None:
        if not self._store.enabled:
            return
        self._store.save(
            {
                "version": 1,
                "clients": [c.model_dump(mode="json") for c in self.clients.values()],
                "access_tokens": [t.model_dump(mode="json") for t in self.access_tokens.values()],
                "refresh_tokens": [t.model_dump(mode="json") for t in self.refresh_tokens.values()],
                "pairs": dict(self._access_to_refresh_map),
            }
        )

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        await super().register_client(client_info)
        self._persist()

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        token = await super().exchange_authorization_code(client, authorization_code)
        self._persist()
        return token

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        token = await super().exchange_refresh_token(client, refresh_token, scopes)
        self._persist()
        return token

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        await super().revoke_token(token)
        self._persist()

    async def load_access_token(self, token: str) -> AccessToken | None:  # type: ignore[override]
        """Expire an access token *without* taking its refresh token with it.

        The parent treats an expired access token as "revoke the pair", so the
        first request a client makes with a token that has just passed its
        one-hour lifetime silently destroys the refresh token too — and the
        refresh the client attempts next fails with ``invalid_grant``, which
        Claude.ai reports as "disconnected, log in again". Clients normally
        refresh *before* expiry, so this only bites the first time one is late,
        which is exactly how the connector lost its session on 2026-09-12.
        RFC 6749 §6 keeps a refresh token valid until it is used or revoked; an
        access token expiring is neither.
        """
        token_obj = self.access_tokens.get(token)
        if token_obj is None:
            return None
        if token_obj.expires_at is not None and token_obj.expires_at < time.time():
            self.access_tokens.pop(token, None)
            refresh = self._access_to_refresh_map.pop(token, None)
            if refresh is not None:
                # The refresh token stays; it just no longer points at a live
                # access token. exchange_refresh_token() tolerates that.
                self._refresh_to_access_map.pop(refresh, None)
            self._persist()
            return None
        return token_obj

    def _prune_pending(self) -> None:
        now = time.time()
        expired = [key for key, entry in self._pending.items() if entry.expires_at < now]
        for key in expired:
            self._pending.pop(key, None)

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """Defer to the login page instead of issuing a code immediately.

        This is the one method that differs from the parent class: everything
        else about client registration and validation is unchanged.
        """
        if client.client_id not in self.clients:
            raise AuthorizeError(
                error="unauthorized_client",
                error_description=f"Client {client.client_id!r} is not registered.",
            )

        self._prune_pending()
        pending_id = secrets.token_urlsafe(24)
        self._pending[pending_id] = _PendingAuthorization(
            client=client, params=params, expires_at=time.time() + _PENDING_TTL_SECONDS
        )
        logger.info(
            "oauth_authorization_pending",
            client_id=client.client_id,
            client_name=client.client_name,
        )
        return f"{self.login_path}?pending={pending_id}"

    def _issue_code(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """The code-issuing logic InMemoryOAuthProvider.authorize() normally
        runs unconditionally; here it only runs after the password check."""
        code_value = f"auth_{secrets.token_urlsafe(32)}"
        scopes = list(params.scopes or [])
        if client.scope:
            allowed = set(client.scope.split())
            scopes = [scope for scope in scopes if scope in allowed]

        self.auth_codes[code_value] = AuthorizationCode(
            code=code_value,
            client_id=client.client_id,  # type: ignore[arg-type]
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            scopes=scopes,
            expires_at=time.time() + _AUTH_CODE_EXPIRY_SECONDS,
            code_challenge=params.code_challenge,
        )
        return construct_redirect_uri(str(params.redirect_uri), code=code_value, state=params.state)

    # -- HTTP surface --------------------------------------------------------
    def register_routes(self, mcp: FastMCP) -> None:
        """Mount the login form. Call once, after constructing the FastMCP app."""

        @mcp.custom_route(self.login_path, methods=["GET", "POST"], include_in_schema=False)
        async def login(request: Request) -> Response:  # noqa: ANN001
            self._prune_pending()

            if request.method == "GET":
                pending_id = request.query_params.get("pending")
            else:
                form = await request.form()
                pending_id = str(form.get("pending") or "") or None

            pending = self._pending.get(pending_id) if pending_id else None
            if pending is None:
                return HTMLResponse(_EXPIRED_HTML, status_code=400)

            error: str | None = None
            if request.method == "POST":
                form = await request.form()
                supplied = str(form.get("password") or "")
                if secrets.compare_digest(supplied, self._password):
                    self._pending.pop(pending_id, None)  # type: ignore[arg-type]
                    logger.info("oauth_login_succeeded", client_id=pending.client.client_id)
                    redirect_to = self._issue_code(pending.client, pending.params)
                    return RedirectResponse(redirect_to, status_code=302)
                logger.warning("oauth_login_failed", client_id=pending.client.client_id)
                error = "Incorrect password."

            assert pending_id is not None
            return HTMLResponse(
                _render_login_form(pending, pending_id, error=error),
                status_code=401 if error else 200,
            )


_EXPIRED_HTML = """\
<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Spendee MCP</title></head>
<body style="font-family: system-ui, sans-serif; max-width: 28rem; margin: 4rem auto;
             padding: 0 1rem;">
<h2>Link expired</h2>
<p>This authorization link is no longer valid. Go back to your MCP client and start the connection
again.</p>
</body></html>
"""


def _render_login_form(
    pending: _PendingAuthorization, pending_id: str, *, error: str | None
) -> str:
    client_label = pending.client.client_name or pending.client.client_id or "An MCP client"
    error_html = (
        f'<p style="color:#c0392b;margin:0 0 1rem;">{html.escape(error)}</p>' if error else ""
    )
    return f"""\
<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Spendee MCP — Sign in</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; max-width: 26rem; margin: 4rem auto;
          padding: 0 1rem; color: #1a1a1a; }}
  input {{ width: 100%; padding: .65rem; font-size: 1rem; box-sizing: border-box;
           margin: .4rem 0 1rem; border: 1px solid #ccc; border-radius: 6px; }}
  button {{ width: 100%; padding: .65rem; font-size: 1rem; cursor: pointer; border: none;
            border-radius: 6px; background: #1a1a1a; color: white; }}
  .client {{ color: #555; }}
</style></head>
<body>
<h2>Spendee MCP</h2>
<p class="client"><strong>{html.escape(str(client_label))}</strong> is requesting access to this
server (wallets, transactions, budgets).</p>
{error_html}
<form method="post">
  <input type="hidden" name="pending" value="{html.escape(pending_id)}">
  <label for="password">Server password</label>
  <input type="password" name="password" id="password" autofocus required
         autocomplete="current-password">
  <button type="submit">Authorize</button>
</form>
</body></html>
"""


__all__ = ["SharedSecretOAuthProvider"]

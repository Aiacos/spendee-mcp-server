"""Environment-driven configuration.

Secrets only ever arrive via environment variables (or Docker secrets mounted as
env vars). Nothing here reads a credential file and nothing is hardcoded.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Transport = Literal["stdio", "http", "sse"]
AuthMode = Literal["firebase", "static_token", "none"]

#: Where Spendee's web app publishes its Firebase config. The web API key it
#: contains is a public identifier (it ships in every browser bundle), but it can
#: be rotated, so it is discovered at runtime instead of being hardcoded.
DEFAULT_FIREBASE_CONFIG_URL = "https://app.spendee.com/firebase-config"

#: Capability strings surfaced in tool ``meta.capabilities`` and by
#: ``spendee_discover_capabilities``. Stable identifiers, additive only.
CAP_WALLETS_READ = "wallets:read"
CAP_CATEGORIES_READ = "categories:read"
CAP_TRANSACTIONS_READ = "transactions:read"
CAP_TRANSACTIONS_WRITE = "transactions:write"
CAP_TRANSACTIONS_DELETE = "transactions:delete"
CAP_BUDGETS_READ = "budgets:read"
CAP_BUDGETS_WRITE = "budgets:write"
CAP_BUDGETS_DELETE = "budgets:delete"
CAP_BANKS_READ = "banks:read"
CAP_BANKS_SYNC = "banks:sync"


class Settings(BaseSettings):
    """Runtime configuration for the Spendee MCP server."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Spendee connection -------------------------------------------------
    base_url: str = Field(default="https://api.spendee.com", alias="SPENDEE_BASE_URL")
    # Spendee's bank-aggregation API is a second host (the web app's
    # SERVER_BANK_API_URL): bank logins and the "sync account" trigger live
    # there, not on api.spendee.com. Same bearer, same envelope style, but the
    # `service` marker is `aggregator.*` instead of `api.*`.
    bank_base_url: str = Field(default="https://api2.spendee.com", alias="SPENDEE_BANK_API_URL")
    token: SecretStr | None = Field(default=None, alias="SPENDEE_TOKEN")
    auth_header: str = Field(default="Authorization", alias="SPENDEE_AUTH_HEADER")
    auth_scheme: str = Field(default="Bearer", alias="SPENDEE_AUTH_SCHEME")

    # --- Client identity headers -------------------------------------------
    # Spendee's CORS policy advertises these, and probing confirmed they matter:
    # with no client header every call is answered `api.unauthorized`, before the
    # token is even considered. The web client sends Device-Uuid / Spendee-Platform
    # / Spendee-Version; Api-Uuid belongs to the mobile apps. They identify the
    # *client application*, not the user — copy them from an authenticated session
    # of the official client (see README).
    # --- Firebase sign-in (optional alternative to a captured token) --------
    # Spendee's web app authenticates through Firebase and uses the resulting ID
    # token as the bearer. Supplying an email/password lets this server sign in
    # and refresh on its own; a token captured by hand expires in about an hour.
    # Only works for accounts that HAVE a password: an account created with
    # "Sign in with Google/Apple/Facebook" has none.
    email: str | None = Field(default=None, alias="SPENDEE_EMAIL")
    password: SecretStr | None = Field(default=None, alias="SPENDEE_PASSWORD")
    # A Firebase refresh token captured from a real session. This is the path for
    # accounts that sign in with Google/Apple/Facebook: they have no password, but
    # the refresh token regenerates ID tokens indefinitely. `scripts/capture_token`
    # extracts it from a logged-in browser profile.
    refresh_token: SecretStr | None = Field(default=None, alias="SPENDEE_REFRESH_TOKEN")
    firebase_api_key: SecretStr | None = Field(default=None, alias="SPENDEE_FIREBASE_API_KEY")
    firebase_config_url: str = Field(
        default=DEFAULT_FIREBASE_CONFIG_URL, alias="SPENDEE_FIREBASE_CONFIG_URL"
    )

    # Directory for state that must survive a restart: the newest Firebase
    # refresh token (Google rotates it, and only this process sees the rotated
    # value) and the OAuth 2.1 state of this server's own endpoint. Unset means
    # in-memory only — every restart then re-reads SPENDEE_REFRESH_TOKEN and
    # makes OAuth clients log in again. Must be a writable volume in Docker,
    # where the root filesystem is read-only.
    state_dir: str | None = Field(default=None, alias="SPENDEE_STATE_DIR")

    api_uuid: SecretStr | None = Field(default=None, alias="SPENDEE_API_UUID")
    device_uuid: SecretStr | None = Field(default=None, alias="SPENDEE_DEVICE_UUID")
    platform: str | None = Field(default=None, alias="SPENDEE_PLATFORM")
    app_version: str | None = Field(default=None, alias="SPENDEE_VERSION")

    # --- HTTP behaviour -----------------------------------------------------
    timeout_seconds: float = Field(default=30.0, ge=1.0, le=300.0, alias="SPENDEE_TIMEOUT_SECONDS")
    retry_attempts: int = Field(default=3, ge=1, le=10, alias="SPENDEE_RETRY_ATTEMPTS")
    retry_backoff_seconds: float = Field(
        default=0.5, ge=0.0, le=30.0, alias="SPENDEE_RETRY_BACKOFF_SECONDS"
    )
    user_agent: str = Field(default="spendee-mcp-server/0.2.0", alias="SPENDEE_USER_AGENT")

    # --- Capability flags (safe-by-default) ---------------------------------
    enable_write_tools: bool = Field(default=False, alias="SPENDEE_ENABLE_WRITE_TOOLS")
    enable_delete_tools: bool = Field(default=False, alias="SPENDEE_ENABLE_DELETE_TOOLS")
    enable_budget_tools: bool = Field(default=True, alias="SPENDEE_ENABLE_BUDGET_TOOLS")
    # Bank sync is mutating (it queues a refresh at the aggregator) but not
    # destructive; still off by default like every other mutating capability.
    enable_sync_tools: bool = Field(default=False, alias="SPENDEE_ENABLE_SYNC_TOOLS")

    # --- MCP transport ------------------------------------------------------
    transport: Transport = Field(default="stdio", alias="MCP_TRANSPORT")
    http_host: str = Field(default="0.0.0.0", alias="MCP_HTTP_HOST")
    http_port: int = Field(default=8000, ge=1, le=65535, alias="MCP_HTTP_PORT")

    # --- OAuth 2.1 protection for the HTTP transport -------------------------
    # Off by default: local/dev stdio use never needs it, and enabling it wrong
    # (wrong public_url) breaks the transport rather than degrading gracefully.
    # Clients that support MCP "custom connectors" (Claude.ai in particular)
    # refuse to register a remote server with no OAuth at all, independent of
    # TLS — this is what actually satisfies that requirement, gated behind one
    # shared secret since Spendee offers no OAuth app registry to delegate to.
    enable_oauth: bool = Field(default=False, alias="SPENDEE_MCP_ENABLE_OAUTH")
    oauth_password: SecretStr | None = Field(default=None, alias="SPENDEE_MCP_OAUTH_PASSWORD")
    # The externally-visible URL clients actually reach this server at (e.g. a
    # Tailscale Funnel or reverse-proxy hostname) — embedded in OAuth discovery
    # metadata. Must be exact: 127.0.0.1 or an internal Docker hostname here
    # will make the flow fail for every external client.
    public_url: str | None = Field(default=None, alias="SPENDEE_MCP_PUBLIC_URL")
    # Optional pre-registered ("static") client credentials. Dynamic client
    # registration (RFC 7591) is the normal path and stays enabled, but some
    # clients fail at that step and instead offer fields to paste a client
    # id/secret in by hand — Claude.ai says so explicitly in its own error.
    # Setting these registers exactly one client at startup so that path works.
    oauth_client_id: str | None = Field(default=None, alias="SPENDEE_MCP_OAUTH_CLIENT_ID")
    oauth_client_secret: SecretStr | None = Field(
        default=None, alias="SPENDEE_MCP_OAUTH_CLIENT_SECRET"
    )
    # Redirect URIs the static client is allowed to come back to. Defaults cover
    # Claude's web and desktop callbacks; override for any other client.
    oauth_redirect_uris: str = Field(
        default="https://claude.ai/api/mcp/auth_callback,https://claude.com/api/mcp/auth_callback",
        alias="SPENDEE_MCP_OAUTH_REDIRECT_URIS",
    )

    # --- Observability ------------------------------------------------------
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_format: Literal["json", "console"] = Field(default="json", alias="LOG_FORMAT")

    @field_validator("base_url", "bank_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith(("http://", "https://")):
            raise ValueError("Spendee base URLs must start with http:// or https://")
        return value.rstrip("/")

    @field_validator("log_level")
    @classmethod
    def _normalise_level(cls, value: str) -> str:
        level = value.strip().upper()
        allowed = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"}
        if level not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(allowed)}")
        return level

    @field_validator("auth_scheme")
    @classmethod
    def _clean_scheme(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _require_oauth_settings_when_enabled(self) -> Settings:
        if not self.enable_oauth:
            return self
        password = _secret_str(self.oauth_password)
        if password is None or len(password) < 12:
            raise ValueError(
                "SPENDEE_MCP_ENABLE_OAUTH=true requires SPENDEE_MCP_OAUTH_PASSWORD "
                "(at least 12 characters)."
            )
        public_url = (self.public_url or "").strip()
        # Loopback is the one accepted http:// exception (RFC 8252 §8.3):
        # a local dev/test client on the same box, not a real deployment.
        is_loopback_http = public_url.startswith(("http://127.0.0.1", "http://localhost"))
        if not (public_url.startswith("https://") or is_loopback_http):
            raise ValueError(
                "SPENDEE_MCP_ENABLE_OAUTH=true requires SPENDEE_MCP_PUBLIC_URL, the exact "
                "https:// URL clients reach this server at (e.g. a Tailscale Funnel or "
                "reverse-proxy hostname). A wrong value breaks the OAuth flow for every client."
            )
        if self.transport == "stdio":
            raise ValueError(
                "SPENDEE_MCP_ENABLE_OAUTH=true has no effect under MCP_TRANSPORT=stdio "
                "(stdio has no network listener to protect). Set MCP_TRANSPORT=http."
            )
        return self

    # --- Derived helpers ----------------------------------------------------
    @property
    def has_token(self) -> bool:
        token = self.token.get_secret_value() if self.token else ""
        return bool(token.strip())

    @property
    def has_login_credentials(self) -> bool:
        password = _secret_str(self.password)
        return bool((self.email or "").strip() and password)

    @property
    def has_refresh_token(self) -> bool:
        return bool(_secret_str(self.refresh_token))

    @property
    def state_directory(self) -> str | None:
        """Configured state directory, treating blank as unset."""
        return (self.state_dir or "").strip() or None

    @property
    def persistence_enabled(self) -> bool:
        return self.state_directory is not None

    @property
    def auth_mode(self) -> AuthMode:
        """How this server will authenticate.

        Precedence, most self-sufficient first: a refresh token and an
        email/password both drive Firebase and survive token expiry, so they win
        over a static token that dies in an hour. A refresh token is preferred
        over a password because it needs no stored password and works for
        social-login accounts.
        """
        if self.has_refresh_token or self.has_login_credentials:
            return "firebase"
        return "static_token" if self.has_token else "none"

    @property
    def is_authenticated(self) -> bool:
        return self.auth_mode != "none"

    def auth_headers(self) -> dict[str, str]:
        """Build the auth header, or an empty dict when unauthenticated.

        The header name and scheme are configurable because Spendee's real auth
        scheme is not publicly documented and has changed historically.
        """
        if not self.has_token:
            return {}
        token = self.token.get_secret_value().strip()  # type: ignore[union-attr]
        value = f"{self.auth_scheme} {token}".strip() if self.auth_scheme else token
        return {self.auth_header: value}

    def client_headers(self) -> dict[str, str]:
        """Client-identity headers, omitting any that are not configured.

        Sending a header with an empty value is worse than not sending it, so
        unset values are dropped rather than defaulted: there is no sensible
        invented value for a device identifier.
        """
        candidates: dict[str, str | None] = {
            "Api-Uuid": _secret_str(self.api_uuid),
            "Device-Uuid": _secret_str(self.device_uuid),
            "Spendee-Platform": (self.platform or "").strip() or None,
            "Spendee-Version": (self.app_version or "").strip() or None,
        }
        return {name: value for name, value in candidates.items() if value}

    @property
    def configured_client_headers(self) -> list[str]:
        """Names (never values) of the client headers that will be sent."""
        return sorted(self.client_headers())

    @property
    def oauth_password_value(self) -> str | None:
        return _secret_str(self.oauth_password)

    @property
    def oauth_client_secret_value(self) -> str | None:
        return _secret_str(self.oauth_client_secret)

    @property
    def has_static_oauth_client(self) -> bool:
        return bool((self.oauth_client_id or "").strip() and self.oauth_client_secret_value)

    @property
    def oauth_redirect_uri_list(self) -> list[str]:
        return [uri.strip() for uri in self.oauth_redirect_uris.split(",") if uri.strip()]

    def capabilities(self) -> list[str]:
        """Capabilities currently enabled by configuration (flags only, no probing)."""
        caps = [CAP_WALLETS_READ, CAP_CATEGORIES_READ, CAP_TRANSACTIONS_READ, CAP_BANKS_READ]
        if self.enable_sync_tools:
            caps.append(CAP_BANKS_SYNC)
        if self.enable_write_tools:
            caps.append(CAP_TRANSACTIONS_WRITE)
        if self.enable_delete_tools:
            caps.append(CAP_TRANSACTIONS_DELETE)
        if self.enable_budget_tools:
            caps.append(CAP_BUDGETS_READ)
            if self.enable_write_tools:
                caps.append(CAP_BUDGETS_WRITE)
            if self.enable_delete_tools:
                caps.append(CAP_BUDGETS_DELETE)
        return caps

    def safe_summary(self) -> dict[str, object]:
        """Loggable view of the configuration. Never contains the token itself."""
        return {
            "base_url": self.base_url,
            "bank_base_url": self.bank_base_url,
            "auth_header": self.auth_header,
            "auth_mode": self.auth_mode,
            "token_configured": self.has_token,
            "login_configured": self.has_login_credentials,
            "refresh_token_configured": self.has_refresh_token,
            "state_dir": self.state_directory,
            # Names only: Api-Uuid identifies the client app and is credential-like.
            "client_headers": self.configured_client_headers,
            "timeout_seconds": self.timeout_seconds,
            "retry_attempts": self.retry_attempts,
            "transport": self.transport,
            "oauth_enabled": self.enable_oauth,
            "oauth_public_url": self.public_url if self.enable_oauth else None,
            "write_tools": self.enable_write_tools,
            "delete_tools": self.enable_delete_tools,
            "budget_tools": self.enable_budget_tools,
            "sync_tools": self.enable_sync_tools,
            "log_level": self.log_level,
        }


def _secret_str(value: SecretStr | None) -> str | None:
    """Unwrap a SecretStr, treating blank as absent."""
    if value is None:
        return None
    return value.get_secret_value().strip() or None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton. Call ``get_settings.cache_clear()`` in tests."""
    return Settings()


__all__ = ["Settings", "get_settings", "Transport"]

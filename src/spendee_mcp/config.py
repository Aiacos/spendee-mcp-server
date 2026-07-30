"""Environment-driven configuration.

Secrets only ever arrive via environment variables (or Docker secrets mounted as
env vars). Nothing here reads a credential file and nothing is hardcoded.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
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
    user_agent: str = Field(default="spendee-mcp-server/0.1.0", alias="SPENDEE_USER_AGENT")

    # --- Capability flags (safe-by-default) ---------------------------------
    enable_write_tools: bool = Field(default=False, alias="SPENDEE_ENABLE_WRITE_TOOLS")
    enable_delete_tools: bool = Field(default=False, alias="SPENDEE_ENABLE_DELETE_TOOLS")
    enable_budget_tools: bool = Field(default=True, alias="SPENDEE_ENABLE_BUDGET_TOOLS")

    # --- MCP transport ------------------------------------------------------
    transport: Transport = Field(default="stdio", alias="MCP_TRANSPORT")
    http_host: str = Field(default="0.0.0.0", alias="MCP_HTTP_HOST")
    http_port: int = Field(default=8000, ge=1, le=65535, alias="MCP_HTTP_PORT")

    # --- Observability ------------------------------------------------------
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_format: Literal["json", "console"] = Field(default="json", alias="LOG_FORMAT")

    @field_validator("base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith(("http://", "https://")):
            raise ValueError("SPENDEE_BASE_URL must start with http:// or https://")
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

    def capabilities(self) -> list[str]:
        """Capabilities currently enabled by configuration (flags only, no probing)."""
        caps = [CAP_WALLETS_READ, CAP_CATEGORIES_READ, CAP_TRANSACTIONS_READ]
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
            "auth_header": self.auth_header,
            "auth_mode": self.auth_mode,
            "token_configured": self.has_token,
            "login_configured": self.has_login_credentials,
            "refresh_token_configured": self.has_refresh_token,
            # Names only: Api-Uuid identifies the client app and is credential-like.
            "client_headers": self.configured_client_headers,
            "timeout_seconds": self.timeout_seconds,
            "retry_attempts": self.retry_attempts,
            "transport": self.transport,
            "write_tools": self.enable_write_tools,
            "delete_tools": self.enable_delete_tools,
            "budget_tools": self.enable_budget_tools,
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

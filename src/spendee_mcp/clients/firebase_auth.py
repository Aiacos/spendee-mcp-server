"""Firebase Authentication: sign-in and token refresh.

Spendee's web app authenticates through Firebase (project ``spendee-app``) and
uses the resulting ID token as the ``Authorization`` bearer for
``api.spendee.com``. This module implements that exchange so the server can log
in on its own instead of relying on a hand-captured token that expires in an hour.

Three caveats the caller must handle:

* an ID token lives ~1 hour; the refresh token is long-lived and is what keeps a
  session alive. :class:`FirebaseAuthenticator` refreshes ahead of expiry;
* **only password accounts can sign in this way.** An account created with
  "Sign in with Google/Apple/Facebook" has no password, and the error raised for
  that case says so explicitly rather than looking like a typo'd password;
* Google **may rotate the refresh token** on any refresh. The rotated value is
  the only one guaranteed to keep working, and it exists nowhere but this
  process — so with a :class:`~..utils.state.StateStore` it is written to disk
  immediately, and a restart resumes from it instead of from the (older)
  captured ``SPENDEE_REFRESH_TOKEN``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx

from ..config import DEFAULT_FIREBASE_CONFIG_URL
from ..errors import AuthenticationError, ConfigurationError, TransportError
from ..logging_config import get_logger
from ..utils.state import StateStore

logger = get_logger(__name__)

IDENTITY_TOOLKIT = "https://identitytoolkit.googleapis.com/v1"
SECURE_TOKEN = "https://securetoken.googleapis.com/v1/token"

#: Refresh this many seconds before the token actually expires.
_REFRESH_MARGIN_SECONDS = 120

#: Firebase error codes that mean "these credentials will never work", as
#: opposed to a transient failure worth retrying.
_CREDENTIAL_ERRORS = {
    "EMAIL_NOT_FOUND",
    "INVALID_PASSWORD",
    "INVALID_LOGIN_CREDENTIALS",
    "INVALID_EMAIL",
    "MISSING_PASSWORD",
}


@dataclass
class FirebaseSession:
    id_token: str
    refresh_token: str
    expires_at: float
    user_id: str | None = None

    @property
    def is_fresh(self) -> bool:
        return time.time() < self.expires_at - _REFRESH_MARGIN_SECONDS


class FirebaseAuthenticator:
    """Signs in with email/password and keeps a fresh ID token available.

    Thread-safety: concurrent callers of :meth:`id_token` are serialised by a
    lock, so a burst of tool calls triggers one sign-in, not N.
    """

    def __init__(
        self,
        *,
        email: str | None = None,
        password: str | None = None,
        refresh_token: str | None = None,
        api_key: str | None = None,
        config_url: str = DEFAULT_FIREBASE_CONFIG_URL,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        token_store: StateStore | None = None,
    ) -> None:
        if not refresh_token and not (email and password):
            raise ConfigurationError(
                "FirebaseAuthenticator needs either a refresh token or an email/password pair."
            )
        self._email = email
        self._password = password
        #: The captured token from the environment. Kept immutable so it stays
        #: usable as a fallback when a rotated/persisted token is rejected.
        self._refresh_token = refresh_token
        self._api_key = api_key
        self._config_url = config_url
        self._timeout = timeout
        self._transport = transport
        self._store = token_store or StateStore(None, label="firebase")
        #: Newest token Google handed back, kept across an invalidated session.
        self._rotated_refresh_token: str | None = None
        self._session: FirebaseSession | None = None
        self._lock = asyncio.Lock()

    @property
    def can_sign_in(self) -> bool:
        """Whether a full email/password sign-in is possible as a fallback."""
        return bool(self._email and self._password)

    # -- public ------------------------------------------------------------
    async def id_token(self) -> str:
        """Return a valid ID token, refreshing or signing in as needed."""
        async with self._lock:
            if self._session and self._session.is_fresh:
                return self._session.id_token

            # Every refresh token we know of, newest first: the live session's,
            # the one persisted by a previous run, then the captured env value.
            # Trying them in order is what lets an operator recover by pasting a
            # fresh SPENDEE_REFRESH_TOKEN without first deleting the state file.
            tried_refresh = False
            for source, refresh in self._refresh_candidates():
                tried_refresh = True
                try:
                    self._adopt(await self._refresh(refresh))
                except AuthenticationError:
                    logger.info("firebase_refresh_rejected", source=source)
                    self._session = None
                    continue
                logger.info("firebase_token_refreshed", source=source)
                return self._session.id_token  # type: ignore[union-attr]

            if not self.can_sign_in and tried_refresh:
                raise AuthenticationError(
                    "The Firebase refresh token was rejected (revoked or expired) and "
                    "no email/password is set to re-authenticate. Re-capture "
                    "SPENDEE_REFRESH_TOKEN from a fresh browser session.",
                    details={"auth": "refresh_token"},
                )

            self._adopt(await self._sign_in())
            logger.info("firebase_signed_in", user_id=self._session.user_id)  # type: ignore[union-attr]
            return self._session.id_token  # type: ignore[union-attr]

    def invalidate(self) -> None:
        """Discard the cached ID token so the next call mints a new one.

        Used when Spendee rejects a token that has not reached its nominal
        expiry — clock skew, or a session revoked upstream. The refresh token is
        deliberately kept: it is what makes recovery possible without an operator.
        """
        if self._session is not None:
            logger.info("firebase_session_invalidated")
            self._session = None

    async def sign_in_methods(self, email: str | None = None) -> list[str]:
        """Ask Firebase which providers an address can sign in with.

        Used to explain a failure ("this account uses google.com") instead of
        leaving the operator guessing at their password.
        """
        key = await self._resolve_api_key()
        payload = {
            "identifier": email or self._email,
            "continueUri": "https://app.spendee.com",
        }
        try:
            data = await self._post_json(
                f"{IDENTITY_TOOLKIT}/accounts:createAuthUri", params={"key": key}, json=payload
            )
        except Exception:  # noqa: BLE001 - diagnostics must not mask the real error
            return []
        methods = data.get("signinMethods") or data.get("allProviders") or []
        return [str(method) for method in methods]

    # -- refresh-token bookkeeping -----------------------------------------
    def _refresh_candidates(self) -> Iterator[tuple[str, str]]:
        """Yield ``(source, refresh_token)`` newest first, without duplicates."""
        seen: set[str] = set()
        candidates = (
            ("session", self._session.refresh_token if self._session else None),
            ("rotated", self._rotated_refresh_token),
            ("state", self._stored_refresh_token()),
            ("env", self._refresh_token),
        )
        for source, token in candidates:
            if token and token not in seen:
                seen.add(token)
                yield source, token

    def _stored_refresh_token(self) -> str | None:
        if not self._store.enabled:
            return None
        value = self._store.load().get("refresh_token")
        return str(value) if value else None

    def _adopt(self, session: FirebaseSession) -> None:
        """Install a new session and persist its refresh token if it changed."""
        self._session = session
        if session.refresh_token and session.refresh_token != self._rotated_refresh_token:
            self._rotated_refresh_token = session.refresh_token
            if self._store.enabled and session.refresh_token != self._stored_refresh_token():
                self._store.save({"refresh_token": session.refresh_token})
                logger.info("firebase_refresh_token_persisted")

    # -- internals ---------------------------------------------------------
    async def _sign_in(self) -> FirebaseSession:
        if not self.can_sign_in:  # pragma: no cover - guarded by id_token()
            raise AuthenticationError(
                "No email/password configured for Firebase sign-in.",
                details={"auth": "sign_in"},
            )
        key = await self._resolve_api_key()
        try:
            data = await self._post_json(
                f"{IDENTITY_TOOLKIT}/accounts:signInWithPassword",
                params={"key": key},
                json={
                    "email": self._email,
                    "password": self._password,
                    "returnSecureToken": True,
                },
            )
        except AuthenticationError as exc:
            raise await self._explain_sign_in_failure(exc) from None
        return _session_from_sign_in(data)

    async def _refresh(self, refresh_token: str) -> FirebaseSession:
        key = await self._resolve_api_key()
        data = await self._post_json(
            SECURE_TOKEN,
            params={"key": key},
            data={"grant_type": "refresh_token", "refresh_token": refresh_token},
        )
        return FirebaseSession(
            id_token=str(data["id_token"]),
            refresh_token=str(data.get("refresh_token") or refresh_token),
            expires_at=time.time() + float(data.get("expires_in") or 3600),
            user_id=data.get("user_id"),
        )

    async def _explain_sign_in_failure(self, exc: AuthenticationError) -> AuthenticationError:
        """Turn a Firebase error code into advice the operator can act on."""
        code = str(exc.details.get("firebase_code") or "")

        if code == "OPERATION_NOT_ALLOWED":
            return AuthenticationError(
                "Firebase rejected password sign-in: it is disabled for this project. "
                "Use a captured SPENDEE_TOKEN instead.",
                details=exc.details,
            )
        if code == "TOO_MANY_ATTEMPTS_TRY_LATER":
            return AuthenticationError(
                "Firebase temporarily blocked sign-in after too many attempts. Wait, then retry.",
                details=exc.details,
            )
        if code in _CREDENTIAL_ERRORS:
            methods = await self.sign_in_methods()
            social = [m for m in methods if m not in ("password", "emailLink")]
            if social:
                return AuthenticationError(
                    "This Spendee account signs in with "
                    f"{', '.join(social)} — it has no password, so email/password login "
                    "cannot work for it. Either add a password to the account, or drop "
                    "SPENDEE_EMAIL/SPENDEE_PASSWORD and use a captured SPENDEE_TOKEN.",
                    details={**exc.details, "sign_in_methods": methods},
                )
            if methods:
                return AuthenticationError(
                    "Firebase rejected the email/password combination. Check SPENDEE_PASSWORD.",
                    details={**exc.details, "sign_in_methods": methods},
                )
            return AuthenticationError(
                "Firebase does not recognise this address for the Spendee project. Check "
                "SPENDEE_EMAIL, or sign in with a captured SPENDEE_TOKEN instead.",
                details=exc.details,
            )
        return exc

    async def _resolve_api_key(self) -> str:
        if self._api_key:
            return self._api_key
        try:
            data = await self._get_json(self._config_url)
        except Exception as exc:  # noqa: BLE001
            raise ConfigurationError(
                "Could not discover the Firebase API key from Spendee's web app. Set "
                "SPENDEE_FIREBASE_API_KEY explicitly.",
                details={"config_url": self._config_url, "reason": type(exc).__name__},
            ) from exc

        key = ((data or {}).get("config") or {}).get("apiKey")
        if not key:
            raise ConfigurationError(
                "Spendee's firebase-config response contained no apiKey. Set "
                "SPENDEE_FIREBASE_API_KEY explicitly.",
                details={"config_url": self._config_url},
            )
        self._api_key = str(key)
        logger.info("firebase_api_key_discovered", config_url=self._config_url)
        return self._api_key

    # -- HTTP --------------------------------------------------------------
    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(self._timeout), transport=self._transport)

    async def _get_json(self, url: str) -> Any:
        async with self._client() as client:
            response = await client.get(url, headers={"Accept": "application/json"})
        response.raise_for_status()
        return response.json()

    async def _post_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            async with self._client() as client:
                response = await client.post(url, params=params, json=json, data=data)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransportError(
                "Could not reach Firebase to authenticate.",
                details={"reason": type(exc).__name__},
            ) from exc

        try:
            payload = response.json()
        except ValueError:
            payload = {}

        if response.status_code >= 400:
            error = payload.get("error") if isinstance(payload, dict) else None
            code = ""
            if isinstance(error, dict):
                # Firebase puts the actionable code in `message`, e.g. INVALID_PASSWORD.
                code = str(error.get("message") or "").split(":")[0].strip()
            raise AuthenticationError(
                f"Firebase rejected the request: {code or response.status_code}",
                details={"status_code": response.status_code, "firebase_code": code},
            )

        if not isinstance(payload, dict):
            raise AuthenticationError(
                "Firebase returned an unexpected response shape.",
                details={"status_code": response.status_code},
            )
        return payload


def _session_from_sign_in(data: dict[str, Any]) -> FirebaseSession:
    try:
        return FirebaseSession(
            id_token=str(data["idToken"]),
            refresh_token=str(data["refreshToken"]),
            expires_at=time.time() + float(data.get("expiresIn") or 3600),
            user_id=data.get("localId"),
        )
    except KeyError as exc:
        raise AuthenticationError(
            "Firebase sign-in succeeded but returned no token.",
            details={"missing_field": str(exc)},
        ) from exc


__all__ = [
    "FirebaseAuthenticator",
    "FirebaseSession",
    "DEFAULT_FIREBASE_CONFIG_URL",
]

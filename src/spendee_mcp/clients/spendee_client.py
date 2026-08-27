"""Spendee HTTP client.

**Everything in this module is reverse-engineered.** Spendee publishes no stable
public contract for these routes; the paths below are seeded from the archived
``dionysio/spendee`` wrapper and are expected to drift.

Two consequences shaped this design:

* every path lives in :data:`ENDPOINTS` — one dict to patch when a route moves;
* every request/response body key is written once, here, so a rename upstream is
  a one-line change rather than a refactor.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

from ..config import (
    CAP_BANKS_READ,
    CAP_BANKS_SYNC,
    CAP_BUDGETS_DELETE,
    CAP_BUDGETS_READ,
    CAP_BUDGETS_WRITE,
    CAP_CATEGORIES_READ,
    CAP_TRANSACTIONS_DELETE,
    CAP_TRANSACTIONS_READ,
    CAP_TRANSACTIONS_WRITE,
    CAP_WALLETS_READ,
    Settings,
)
from ..errors import AuthenticationError, AuthorizationError, SpendeeError
from ..logging_config import get_logger
from ..utils.dates import to_api_date
from ..utils.state import build_state_store
from .base import BaseAsyncHTTPClient, HTTPResult
from .firebase_auth import FirebaseAuthenticator

logger = get_logger(__name__)


@dataclass(frozen=True)
class Endpoint:
    """One upstream route.

    ``method`` defaults to POST: the observed routes are RPC-style verbs
    (``wallet-create-transaction``) rather than REST resources. If a deployment
    answers 405, flipping the method here is the whole fix.

    ``host`` selects which base URL the path is resolved against: ``"api"``
    (api.spendee.com) or ``"bank"`` — the aggregator at ``SPENDEE_BANK_API_URL``
    (api2.spendee.com), where bank logins and the sync trigger live.
    """

    path: str
    capability: str
    method: str = "POST"
    mutating: bool = False
    destructive: bool = False
    host: str = "api"


#: THE endpoint registry. Patch here — nowhere else — when Spendee moves a route.
ENDPOINTS: dict[str, Endpoint] = {
    "wallet_list": Endpoint("v1/wallet-get-all", CAP_WALLETS_READ),
    "wallet_get": Endpoint("v1/wallet-get", CAP_WALLETS_READ),
    "wallet_categories": Endpoint("v1.4/wallet-get-categories", CAP_CATEGORIES_READ),
    "transactions_list": Endpoint("v1.8/wallet-get-transactions", CAP_TRANSACTIONS_READ),
    "transaction_get": Endpoint("v1.6/wallet-get-transaction", CAP_TRANSACTIONS_READ),
    "transaction_create": Endpoint(
        "v1.5/wallet-create-transaction", CAP_TRANSACTIONS_WRITE, mutating=True
    ),
    "transaction_update": Endpoint(
        "v1.5/wallet-update-transaction", CAP_TRANSACTIONS_WRITE, mutating=True
    ),
    "transaction_delete": Endpoint(
        "v1.5/wallet-delete-transaction",
        CAP_TRANSACTIONS_DELETE,
        mutating=True,
        destructive=True,
    ),
    "budgets_list": Endpoint("v1.7/get-budgets", CAP_BUDGETS_READ),
    "budget_create": Endpoint("v1.7/create-budget", CAP_BUDGETS_WRITE, mutating=True),
    "budget_update": Endpoint("v1.7/edit-budget", CAP_BUDGETS_WRITE, mutating=True),
    "budget_delete": Endpoint(
        "v1.7/delete-budget", CAP_BUDGETS_DELETE, mutating=True, destructive=True
    ),
    # Bank aggregation. Paths recovered from the live web bundle (2026-08-26)
    # and the archived wrapper; the refresh route answered 401 (not 404) to an
    # unauthenticated probe, so the paths exist, but their request/response
    # shapes are still assumptions.
    "bank_logins_list": Endpoint("v1.3/banks-get-all", CAP_BANKS_READ),
    "bank_login_detail": Endpoint(
        "v2/bankLogins/detail", CAP_BANKS_READ, method="GET", host="bank"
    ),
    "bank_login_refresh": Endpoint(
        "v2/logins/refresh", CAP_BANKS_SYNC, method="PUT", mutating=True, host="bank"
    ),
}

# --- Request body field names ----------------------------------------------
# snake_case, VERIFIED against the live API (2026-07-30): the seed values from
# the archived wrapper were camelCase, and the API does not error on an unknown
# key — it silently ignores it. Sending `walletId` therefore returned
# transactions from a *different* wallet entirely, which is far worse than a
# failure. Any new field added here must be verified the same way: send it,
# then confirm the response actually reflects it.
F_WALLET_ID = "wallet_id"
F_WALLET_IDS = "wallet_ids"
F_TRANSACTION_ID = "transaction_id"
F_CATEGORY_ID = "category_id"
F_CATEGORY_IDS = "category_ids"
F_BUDGET_ID = "budget_id"
F_START_DATE = "start_date"
F_END_DATE = "end_date"
F_LIMIT = "limit"
F_OFFSET = "offset"
F_AMOUNT = "amount"
F_CURRENCY = "currency"
F_NOTE = "note"
#: The transaction's own date. Responses carry it as `start_date`.
F_MADE_AT = "start_date"
F_NAME = "name"
F_PERIOD = "period"

# The aggregator (api2) uses camelCase, unlike the main API's snake_case: these
# names come verbatim from the web bundle and the archived wrapper, not from the
# same live verification as the F_* fields above.
F_BANK_LOGIN_ID = "loginId"
F_OAUTH_RETURN_URL = "oAuthReturnUrl"
F_BANK_LOGIN_ID_QUERY = "bankLoginId"
F_INCLUDE_BANK = "includeBank"

#: Where the aggregator sends the user back after an interactive (OAuth/SCA)
#: re-authentication. Mirrors the web app's own return route.
OAUTH_RETURN_URL_TEMPLATE = (
    "https://app.spendee.com/wallet/{wallet_id}/transactions/sync-account/oauth-return"
)


class SpendeeClient(BaseAsyncHTTPClient):
    """Thin, endpoint-aware wrapper over :class:`BaseAsyncHTTPClient`.

    Returns raw decoded payloads. Interpretation is the services layer's job —
    keeping this class free of domain logic is what makes the transport
    replaceable when the upstream contract changes.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        auth_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # Firebase sign-in mints a token per request (and refreshes it), so in
        # that mode the auth header cannot live in the session defaults.
        self.authenticator: FirebaseAuthenticator | None = None
        if settings.auth_mode == "firebase":
            self.authenticator = FirebaseAuthenticator(
                email=(settings.email or "").strip() or None,
                password=(settings.password.get_secret_value() if settings.password else None),
                refresh_token=(
                    settings.refresh_token.get_secret_value() if settings.refresh_token else None
                ),
                api_key=(
                    settings.firebase_api_key.get_secret_value()
                    if settings.firebase_api_key
                    else None
                ),
                config_url=settings.firebase_config_url,
                timeout=settings.timeout_seconds,
                transport=auth_transport,
                # Survives a restart: Google rotates the refresh token, and the
                # rotated value exists only here until it is written down.
                token_store=build_state_store(
                    settings.state_directory, "firebase_session.json", label="firebase"
                ),
            )

        super().__init__(
            base_url=settings.base_url,
            timeout=settings.timeout_seconds,
            retry_attempts=settings.retry_attempts,
            retry_backoff=settings.retry_backoff_seconds,
            default_headers={
                "User-Agent": settings.user_agent,
                **settings.client_headers(),
                # Only the static-token mode can pin the header up front.
                **(settings.auth_headers() if self.authenticator is None else {}),
            },
            transport=transport,
            auth_headers_provider=self._firebase_auth_headers if self.authenticator else None,
            auth_retry_hook=self._reauthenticate if self.authenticator else None,
        )
        self.settings = settings

    async def _reauthenticate(self, error: SpendeeError) -> bool:
        """Drop the cached ID token so the retry mints a fresh one.

        Spendee can reject a token this process still considers valid — a
        revoked session, or clock skew against the ``exp`` claim. Without this
        the operator sees "authentication expired" until they restart the
        server; with it the next attempt simply signs in again.
        """
        if self.authenticator is None:  # pragma: no cover - guarded by the constructor
            return False
        logger.info("spendee_auth_rejected_reauthenticating", error_type=error.error_type)
        self.authenticator.invalidate()
        return True

    async def _firebase_auth_headers(self) -> dict[str, str]:
        """Mint (or reuse) a Firebase ID token and shape it as the auth header."""
        assert self.authenticator is not None  # guarded by the constructor
        id_token = await self.authenticator.id_token()
        scheme = self.settings.auth_scheme
        value = f"{scheme} {id_token}".strip() if scheme else id_token
        return {self.settings.auth_header: value}

    # -- generic ------------------------------------------------------------
    async def call(
        self,
        key: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any | None = None,
        raise_for_status: bool = True,
    ) -> HTTPResult:
        """Invoke a registered endpoint by key."""
        endpoint = ENDPOINTS[key]
        path = endpoint.path
        if endpoint.host == "bank":
            path = f"{self.settings.bank_base_url}/{endpoint.path}"
        return await self.request(
            endpoint.method,
            path,
            params=params,
            json=json,
            raise_for_status=raise_for_status,
        )

    async def payload(self, key: str, **kwargs: Any) -> Any:
        result = await self.call(key, **kwargs)
        return result.payload

    # -- wallets ------------------------------------------------------------
    async def list_wallets(self) -> Any:
        return await self.payload("wallet_list", json={})

    async def get_wallet(self, wallet_id: str) -> Any:
        return await self.payload("wallet_get", json={F_WALLET_ID: wallet_id})

    # -- categories ---------------------------------------------------------
    async def list_categories(self, wallet_id: str | None = None) -> Any:
        body: dict[str, Any] = {}
        if wallet_id:
            body[F_WALLET_ID] = wallet_id
        return await self.payload("wallet_categories", json=body)

    # -- transactions -------------------------------------------------------
    async def list_transactions(
        self,
        *,
        wallet_id: str,
        from_date: date | None = None,
        to_date: date | None = None,
        category_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Any:
        body: dict[str, Any] = {
            F_WALLET_ID: wallet_id,
            F_LIMIT: limit,
            F_OFFSET: offset,
        }
        if from_date:
            body[F_START_DATE] = to_api_date(from_date)
        if to_date:
            body[F_END_DATE] = to_api_date(to_date)
        if category_id:
            body[F_CATEGORY_ID] = category_id
        return await self.payload("transactions_list", json=body)

    async def get_transaction(self, transaction_id: str, wallet_id: str | None = None) -> Any:
        body: dict[str, Any] = {F_TRANSACTION_ID: transaction_id}
        if wallet_id:
            body[F_WALLET_ID] = wallet_id
        return await self.payload("transaction_get", json=body)

    async def create_transaction(
        self,
        *,
        wallet_id: str,
        amount: float | str,
        made_at: str,
        currency: str | None = None,
        category_id: str | None = None,
        note: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {
            F_WALLET_ID: wallet_id,
            F_AMOUNT: amount,
            F_MADE_AT: made_at,
        }
        if currency:
            body[F_CURRENCY] = currency
        if category_id:
            body[F_CATEGORY_ID] = category_id
        if note is not None:
            body[F_NOTE] = note
        return await self.payload("transaction_create", json=body)

    async def update_transaction(
        self,
        *,
        transaction_id: str,
        wallet_id: str,
        amount: float | str | None = None,
        made_at: str | None = None,
        category_id: str | None = None,
        note: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {
            F_TRANSACTION_ID: transaction_id,
            F_WALLET_ID: wallet_id,
        }
        if amount is not None:
            body[F_AMOUNT] = amount
        if made_at is not None:
            body[F_MADE_AT] = made_at
        if category_id is not None:
            body[F_CATEGORY_ID] = category_id
        if note is not None:
            body[F_NOTE] = note
        return await self.payload("transaction_update", json=body)

    async def delete_transaction(self, *, transaction_id: str, wallet_id: str) -> Any:
        return await self.payload(
            "transaction_delete",
            json={F_TRANSACTION_ID: transaction_id, F_WALLET_ID: wallet_id},
        )

    # -- budgets ------------------------------------------------------------
    async def list_budgets(self) -> Any:
        return await self.payload("budgets_list", json={})

    async def create_budget(
        self,
        *,
        name: str,
        amount: float | str,
        period: str,
        currency: str | None = None,
        wallet_ids: list[str] | None = None,
        category_ids: list[str] | None = None,
        starts_at: str | None = None,
        ends_at: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {F_NAME: name, F_AMOUNT: amount, F_PERIOD: period}
        if currency:
            body[F_CURRENCY] = currency
        if wallet_ids:
            body[F_WALLET_IDS] = wallet_ids
        if category_ids:
            body[F_CATEGORY_IDS] = category_ids
        if starts_at:
            body[F_START_DATE] = starts_at
        if ends_at:
            body[F_END_DATE] = ends_at
        return await self.payload("budget_create", json=body)

    async def update_budget(
        self,
        *,
        budget_id: str,
        name: str | None = None,
        amount: float | str | None = None,
        period: str | None = None,
        wallet_ids: list[str] | None = None,
        category_ids: list[str] | None = None,
        starts_at: str | None = None,
        ends_at: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {F_BUDGET_ID: budget_id}
        if name is not None:
            body[F_NAME] = name
        if amount is not None:
            body[F_AMOUNT] = amount
        if period is not None:
            body[F_PERIOD] = period
        if wallet_ids is not None:
            body[F_WALLET_IDS] = wallet_ids
        if category_ids is not None:
            body[F_CATEGORY_IDS] = category_ids
        if starts_at is not None:
            body[F_START_DATE] = starts_at
        if ends_at is not None:
            body[F_END_DATE] = ends_at
        return await self.payload("budget_update", json=body)

    async def delete_budget(self, budget_id: str) -> Any:
        return await self.payload("budget_delete", json={F_BUDGET_ID: budget_id})

    # -- bank logins ---------------------------------------------------------
    async def list_bank_logins(self) -> Any:
        return await self.payload("bank_logins_list", json={})

    async def get_bank_login_detail(self, login_id: str) -> Any:
        return await self.payload(
            "bank_login_detail",
            params={F_BANK_LOGIN_ID_QUERY: login_id, F_INCLUDE_BANK: 1},
        )

    async def refresh_bank_login(self, *, login_id: str, wallet_id: str) -> Any:
        """Queue a bank sync at the aggregator — the web app's "Sync account".

        The ``clientVersion``/``clientPlatform`` query pair is baked into the
        web app's own URL for this route, so it is treated as required.
        """
        return await self.payload(
            "bank_login_refresh",
            params={
                "clientVersion": self.settings.app_version or "master",
                "clientPlatform": "WEB",
            },
            json={
                F_BANK_LOGIN_ID: login_id,
                F_OAUTH_RETURN_URL: OAUTH_RETURN_URL_TEMPLATE.format(wallet_id=wallet_id),
            },
        )

    # -- diagnostics --------------------------------------------------------
    async def probe(self, key: str) -> dict[str, Any]:
        """Call a read endpoint without raising, to observe whether it responds.

        Used by ``spendee_health_check`` / ``spendee_discover_capabilities``: a
        401 means "reachable but unauthenticated", a 404 means "path is stale".

        The verdict must come from the body as well as the status: Spendee answers
        ``HTTP 200`` with an ``api.unauthorized`` envelope when the token is bad,
        so a status-only check reports a healthy server with junk credentials.
        """
        endpoint = ENDPOINTS[key]
        try:
            result = await self.call(key, json={}, raise_for_status=False)
        except Exception as exc:  # noqa: BLE001 - diagnostics must never raise
            return {
                "endpoint": key,
                "path": endpoint.path,
                "reachable": False,
                "error": type(exc).__name__,
            }

        body_error = result.body_error
        rejected = result.status_code in (401, 403) or isinstance(
            body_error, (AuthenticationError, AuthorizationError)
        )
        probe: dict[str, Any] = {
            "endpoint": key,
            "path": endpoint.path,
            "reachable": True,
            "status_code": result.status_code,
            "authenticated": not rejected,
            "ok": result.is_success,
            "elapsed_ms": round(result.elapsed_ms, 2),
        }
        if body_error is not None:
            probe["body_error"] = {
                "type": body_error.error_type,
                "message": body_error.details.get("upstream_message"),
                "service": body_error.details.get("upstream_service"),
            }
        return probe


def endpoint_registry() -> dict[str, dict[str, Any]]:
    """Serialisable view of :data:`ENDPOINTS` for diagnostics tools."""
    return {
        key: {
            "path": endpoint.path,
            "method": endpoint.method,
            "capability": endpoint.capability,
            "mutating": endpoint.mutating,
            "destructive": endpoint.destructive,
            "host": endpoint.host,
        }
        for key, endpoint in ENDPOINTS.items()
    }


__all__ = ["SpendeeClient", "Endpoint", "ENDPOINTS", "endpoint_registry"]

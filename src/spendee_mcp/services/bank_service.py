"""Bank-login domain logic: listing connections and triggering syncs.

The sync trigger is the web app's "Sync account" button. It is asynchronous on
Spendee's side — the aggregator queues a refresh at the bank and answers with a
URL whose path says whether the queueing worked (see
:class:`~..models.banks.BankSyncResult`). This service never polls that URL: the
refreshed transactions simply appear in the wallet once the bank answers.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..clients.spendee_client import SpendeeClient
from ..errors import SchemaError, ValidationError
from ..logging_config import get_logger
from ..models.banks import BankLogin, BankSyncResult
from ..utils.dates import coerce_datetime
from ..utils.normalize import as_list, as_mapping, pick, to_bool, to_str

logger = get_logger(__name__)


def _wallet_ids_of(raw: Mapping[str, Any]) -> list[str]:
    """Collect the wallet ids a login feeds, across the shapes seen so far.

    ``banks-get-all`` nests them under ``wallets``/``accounts`` records;
    ``bankLogins/detail`` calls the field ``walletId`` inside ``accounts``.
    """
    ids: list[str] = []
    for record in as_list(raw.get("wallets") or raw.get("accounts")):
        if not isinstance(record, Mapping):
            continue
        wallet_id = to_str(pick(record, "walletId", "wallet_id", "id"))
        if wallet_id and wallet_id not in ids:
            ids.append(wallet_id)
    return ids


def normalize_bank_login(raw: Mapping[str, Any]) -> BankLogin | None:
    """Map one raw login record onto :class:`BankLogin`; ``None`` without an id."""
    login_id = to_str(
        pick(raw, "id", "bankLoginId", "bank_login_id", "loginId", "login_id", context="bank.id")
    )
    if not login_id:
        return None

    provider = raw.get("provider")
    provider = provider if isinstance(provider, Mapping) else {}
    return BankLogin(
        id=login_id,
        provider_name=to_str(
            pick(raw, "provider_name", "providerName", "name") or pick(provider, "name")
        ),
        provider_code=to_str(pick(raw, "provider_code", "providerCode", "code")),
        country=to_str(pick(raw, "country", "countryCode", "country_code")),
        refresh_possible=to_bool(pick(raw, "refresh_possible", "refreshPossible")),
        refresh_at=coerce_datetime(pick(raw, "refresh_at", "refreshAt", "last_refresh_at")),
        wallet_ids=_wallet_ids_of(raw),
    )


def classify_sync_url(url: str | None) -> str:
    if not url:
        return "unknown"
    if "/finish/error" in url:
        return "failed"
    if "/wait" in url:
        return "started"
    return "action_required"


class BankService:
    def __init__(self, client: SpendeeClient) -> None:
        self.client = client

    async def list_logins(self) -> list[BankLogin]:
        payload = await self.client.list_bank_logins()
        records = as_list(payload, "bankLogins", "banks", "logins", context="bank_logins_list")
        logins: list[BankLogin] = []
        skipped = 0
        for record in records:
            login = normalize_bank_login(record) if isinstance(record, Mapping) else None
            if login is None:
                skipped += 1
                continue
            logins.append(login)
        if skipped:
            logger.warning("bank_logins_skipped", count=skipped, reason="missing_id")
        if not logins and records:
            raise SchemaError(
                "Spendee returned bank-login records this server could not interpret. "
                "The upstream response shape has probably changed.",
                details={"records": len(records)},
            )
        return logins

    async def _resolve_wallet_id(self, login: BankLogin) -> str:
        """Find a wallet for the OAuth return URL, via the detail route if needed."""
        if login.wallet_ids:
            return login.wallet_ids[0]
        payload = await self.client.get_bank_login_detail(login.id)
        detail = as_mapping(payload, context="bank_login_detail")
        wallet_ids = _wallet_ids_of(detail)
        if wallet_ids:
            return wallet_ids[0]
        raise ValidationError(
            f"Could not resolve a wallet for bank login {login.id!r}; pass wallet_id explicitly.",
            details={"login_id": login.id},
        )

    async def sync_login(
        self, login_id: str, *, wallet_id: str | None = None, provider_name: str | None = None
    ) -> BankSyncResult:
        """Queue one refresh, resolving the wallet when the caller did not."""
        if wallet_id is None:
            login = next((item for item in await self.list_logins() if item.id == login_id), None)
            wallet_id = await self._resolve_wallet_id(login or BankLogin(id=login_id))
            if login is not None and provider_name is None:
                provider_name = login.provider_name
        payload = await self.client.refresh_bank_login(login_id=login_id, wallet_id=wallet_id)
        record = as_mapping(payload, context="bank_login_refresh")
        url = to_str(pick(record, "url", "redirectUrl", "redirect_url", context="bank_sync.url"))
        return BankSyncResult(
            login_id=login_id,
            status=classify_sync_url(url),  # type: ignore[arg-type]
            url=url,
            provider_name=provider_name,
        )

    async def sync_all(self) -> list[BankSyncResult]:
        """Queue a refresh for every login the aggregator will accept one for.

        Logins whose ``refresh_possible`` is explicitly false are reported as
        skipped instead of being sent — the aggregator throttles per bank, and
        asking anyway just burns the two-attempt auth budget on a known no.
        """
        results: list[BankSyncResult] = []
        for login in await self.list_logins():
            if login.refresh_possible is False:
                logger.info("bank_sync_skipped", login_id=login.id, reason="refresh_not_possible")
                results.append(
                    BankSyncResult(
                        login_id=login.id,
                        status="skipped",
                        provider_name=login.provider_name,
                        detail="The aggregator reports a refresh is not possible right now.",
                    )
                )
                continue
            try:
                wallet_id = await self._resolve_wallet_id(login)
            except ValidationError:
                logger.warning("bank_sync_no_wallet", login_id=login.id)
                results.append(
                    BankSyncResult(
                        login_id=login.id,
                        status="skipped",
                        provider_name=login.provider_name,
                        detail="No wallet could be resolved for this login.",
                    )
                )
                continue
            payload = await self.client.refresh_bank_login(login_id=login.id, wallet_id=wallet_id)
            record = as_mapping(payload, context="bank_login_refresh")
            url = to_str(pick(record, "url", "redirectUrl", "redirect_url"))
            results.append(
                BankSyncResult(
                    login_id=login.id,
                    status=classify_sync_url(url),  # type: ignore[arg-type]
                    url=url,
                    provider_name=login.provider_name,
                )
            )
        return results


__all__ = ["BankService", "normalize_bank_login", "classify_sync_url"]

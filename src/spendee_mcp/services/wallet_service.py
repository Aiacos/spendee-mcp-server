"""Wallet domain logic."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..clients.spendee_client import SpendeeClient
from ..errors import NotFoundError, SchemaError
from ..logging_config import get_logger
from ..models.wallets import Wallet
from ..utils.dates import coerce_datetime
from ..utils.normalize import as_list, as_mapping, pick, to_bool, to_decimal, to_str

logger = get_logger(__name__)


def normalize_wallet(raw: Mapping[str, Any]) -> Wallet | None:
    """Map one raw wallet record onto :class:`Wallet`.

    Returns ``None`` when the record has no usable id — a record we cannot
    address is worse than no record, and dropping it keeps the rest of the list
    usable.
    """
    wallet_id = to_str(pick(raw, "id", "walletId", "wallet_id", "_id", "uuid", context="wallet.id"))
    if not wallet_id:
        return None

    return Wallet(
        id=wallet_id,
        name=to_str(pick(raw, "name", "title", "walletName")),
        currency=to_str(pick(raw, "currency", "currencyCode", "currency_code")),
        balance=to_decimal(pick(raw, "balance", "currentBalance", "current_balance")),
        starting_balance=to_decimal(
            pick(raw, "startingBalance", "starting_balance", "initialBalance")
        ),
        type=to_str(pick(raw, "type", "walletType", "kind")),
        is_shared=to_bool(pick(raw, "isShared", "is_shared", "shared")),
        is_bank=to_bool(pick(raw, "isBank", "is_bank", "bankLogin", "isBankWallet")),
        created_at=coerce_datetime(pick(raw, "createdAt", "created_at", "created")),
        updated_at=coerce_datetime(pick(raw, "updatedAt", "updated_at", "modified")),
    )


class WalletService:
    def __init__(self, client: SpendeeClient) -> None:
        self.client = client

    async def list_wallets(self) -> list[Wallet]:
        payload = await self.client.list_wallets()
        records = as_list(payload, "wallets", context="wallet_list")
        wallets: list[Wallet] = []
        skipped = 0
        for record in records:
            wallet = normalize_wallet(record) if isinstance(record, Mapping) else None
            if wallet is None:
                skipped += 1
                continue
            wallets.append(wallet)
        if skipped:
            logger.warning("wallets_skipped", count=skipped, reason="missing_id")
        if not wallets and records:
            raise SchemaError(
                "Spendee returned wallet records this server could not interpret. "
                "The upstream response shape has probably changed.",
                details={"records": len(records)},
            )
        return wallets

    async def get_wallet(self, wallet_id: str) -> Wallet:
        """Fetch one wallet, falling back to the list endpoint.

        The dedicated single-wallet route is the least verified of the read
        endpoints, so a 404 there is treated as "route may be stale" and the
        answer is recomputed from the list instead of failing the tool.
        """
        try:
            payload = await self.client.get_wallet(wallet_id)
            record = as_mapping(payload, "wallet", context="wallet_get")
            wallet = normalize_wallet(record) if record else None
            if wallet is not None:
                return wallet
            logger.info("wallet_get_empty_fallback", wallet_id=wallet_id)
        except NotFoundError:
            logger.info("wallet_get_404_fallback", wallet_id=wallet_id)

        for wallet in await self.list_wallets():
            if wallet.id == wallet_id:
                return wallet

        raise NotFoundError(
            f"No wallet with id {wallet_id!r} is visible to this account.",
            details={"wallet_id": wallet_id},
        )


__all__ = ["WalletService", "normalize_wallet"]

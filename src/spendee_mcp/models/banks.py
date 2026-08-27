"""Bank-login models (Spendee's aggregator, api2)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from .common import BaseSpendeeModel


class BankLogin(BaseSpendeeModel):
    """One connection between the Spendee account and a bank provider.

    Only ``id`` is guaranteed. ``refresh_possible`` reflects the aggregator's
    own throttle (banks limit how often they can be polled); ``wallet_ids``
    lists the Spendee wallets fed by this connection, when the payload says.
    """

    id: str
    provider_name: str | None = None
    provider_code: str | None = None
    country: str | None = None
    refresh_possible: bool | None = None
    refresh_at: datetime | None = None
    wallet_ids: list[str] = []


class BankSyncResult(BaseSpendeeModel):
    """Outcome of queueing one bank refresh.

    The aggregator answers with a URL, and the URL is the verdict:

    * ``/wait``          -> ``started``: the refresh is queued server-side;
    * ``/finish/error``  -> ``failed``;
    * anything else      -> ``action_required``: the bank wants an interactive
      re-authentication (PSD2 SCA) that only a human at ``url`` can complete.

    ``skipped`` means this server chose not to ask (throttled by the
    aggregator, or no wallet to build the return URL from); ``detail`` says why.
    """

    login_id: str
    status: Literal["started", "failed", "action_required", "skipped", "unknown"]
    url: str | None = None
    provider_name: str | None = None
    detail: str | None = None


__all__ = ["BankLogin", "BankSyncResult"]

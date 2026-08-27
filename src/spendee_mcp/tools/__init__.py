"""MCP binding layer.

Rules for this package:

* it contains no HTTP and no normalisation logic — only parameter validation,
  capability checks and envelope shaping;
* every tool returns a JSON-serialisable ``dict`` and never raises, so a failing
  call still produces a structured, machine-readable answer.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError as PydanticValidationError

from ..clients.spendee_client import SpendeeClient
from ..config import Settings
from ..errors import CapabilityDisabledError, ConfigurationError, SpendeeError, ValidationError
from ..logging_config import get_logger
from ..models.common import error_response
from ..services import (
    BankService,
    BudgetService,
    CategoryService,
    TransactionService,
    WalletService,
)

logger = get_logger(__name__)


@dataclass
class ToolContext:
    """Dependencies shared by every tool."""

    settings: Settings
    client: SpendeeClient

    def __post_init__(self) -> None:
        self.wallets = WalletService(self.client)
        self.categories = CategoryService(self.client)
        self.transactions = TransactionService(self.client)
        self.budgets = BudgetService(self.client)
        self.banks = BankService(self.client)

    def require_auth(self) -> None:
        """Fail fast, and clearly, instead of sending an unauthenticated request.

        Either credential style satisfies this: a captured ``SPENDEE_TOKEN`` or a
        ``SPENDEE_EMAIL``/``SPENDEE_PASSWORD`` pair for Firebase sign-in.
        """
        if not self.settings.is_authenticated:
            raise ConfigurationError(
                "No Spendee credentials configured. Set SPENDEE_TOKEN (captured from a real "
                "session), or SPENDEE_EMAIL and SPENDEE_PASSWORD to sign in through Firebase. "
                "Run spendee_health_check for a full configuration report.",
                details={"missing_env": ["SPENDEE_TOKEN", "SPENDEE_EMAIL+SPENDEE_PASSWORD"]},
            )

    def require_capability(self, capability: str) -> None:
        if capability not in self.settings.capabilities():
            raise CapabilityDisabledError(
                f"Capability {capability!r} is disabled. Enable the matching "
                "SPENDEE_ENABLE_* flag and restart the server.",
                details={
                    "capability": capability,
                    "enabled_capabilities": self.settings.capabilities(),
                },
            )

    def capabilities(self) -> list[str]:
        return self.settings.capabilities()


def to_domain_validation_error(exc: PydanticValidationError) -> ValidationError:
    """Turn a pydantic error into a compact, agent-readable domain error."""
    fields = [
        {
            "field": ".".join(str(part) for part in error.get("loc", ())) or "(root)",
            "problem": error.get("msg", "invalid value"),
        }
        for error in exc.errors()[:10]
    ]
    summary = "; ".join(f"{item['field']}: {item['problem']}" for item in fields)
    return ValidationError(
        f"Invalid tool input. {summary}",
        details={"fields": fields},
    )


def tool_handler(
    func: Callable[..., Awaitable[dict[str, Any]]],
) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Convert any failure into the standard JSON error envelope."""

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return await func(*args, **kwargs)
        except PydanticValidationError as exc:
            return error_response(to_domain_validation_error(exc), tool=func.__name__)
        except SpendeeError as exc:
            logger.info("tool_error", tool=func.__name__, error_type=exc.error_type)
            return error_response(exc, tool=func.__name__)
        except Exception as exc:  # noqa: BLE001 - a tool must never propagate
            logger.exception("tool_unexpected_error", tool=func.__name__)
            return error_response(
                SpendeeError(
                    "Unexpected internal error while handling the tool call.",
                    details={"reason": type(exc).__name__},
                ),
                tool=func.__name__,
            )

    return wrapper


__all__ = ["ToolContext", "tool_handler", "to_domain_validation_error"]

"""Shared test helpers.

Every test runs against ``httpx.MockTransport``: the suite never opens a socket,
never needs credentials, and cannot accidentally touch a real Spendee account.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from spendee_mcp.clients.spendee_client import SpendeeClient
from spendee_mcp.config import Settings
from spendee_mcp.server import ServerBundle, build_server

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def make_settings(**overrides: Any) -> Settings:
    """Build hermetic settings: no ``.env``, no ambient environment leakage."""
    values: dict[str, Any] = {
        "SPENDEE_BASE_URL": "https://api.test.local",
        "SPENDEE_TOKEN": "test-token-abc123",
        "SPENDEE_TIMEOUT_SECONDS": 5,
        "SPENDEE_RETRY_ATTEMPTS": 3,
        # No real waiting in tests.
        "SPENDEE_RETRY_BACKOFF_SECONDS": 0.0,
        "SPENDEE_ENABLE_WRITE_TOOLS": False,
        "SPENDEE_ENABLE_DELETE_TOOLS": False,
        "SPENDEE_ENABLE_BUDGET_TOOLS": True,
        "MCP_TRANSPORT": "stdio",
        "LOG_LEVEL": "CRITICAL",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


class RecordingTransport(httpx.MockTransport):
    """MockTransport that keeps every request for assertions."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []

        def _wrapped(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        super().__init__(_wrapped)

    @property
    def call_count(self) -> int:
        return len(self.requests)

    def body_of(self, index: int = 0) -> dict[str, Any]:
        raw = self.requests[index].content
        return json.loads(raw) if raw else {}

    def path_of(self, index: int = 0) -> str:
        return self.requests[index].url.path


def json_handler(
    payload: Any,
    status_code: int = 200,
) -> Callable[[httpx.Request], httpx.Response]:
    """Handler always answering with the same JSON payload."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=payload)

    return handler


def route_handler(routes: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    """Handler dispatching on the last path segment.

    ``routes`` maps a segment (e.g. ``wallet-get-all``) to a payload or to a
    ``(status_code, payload)`` tuple.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        segment = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        if segment not in routes:
            return httpx.Response(404, json={"message": f"unmapped route {segment}"})
        entry = routes[segment]
        if isinstance(entry, tuple):
            status_code, payload = entry
        else:
            status_code, payload = 200, entry
        return httpx.Response(status_code, json=payload)

    return handler


def sequence_handler(
    responses: list[tuple[int, Any]],
) -> Callable[[httpx.Request], httpx.Response]:
    """Handler replaying a fixed sequence, repeating the last entry when drained."""
    remaining = list(responses)

    def handler(_request: httpx.Request) -> httpx.Response:
        status_code, payload = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return httpx.Response(status_code, json=payload)

    return handler


def make_client(
    handler: Callable[[httpx.Request], httpx.Response],
    **setting_overrides: Any,
) -> tuple[SpendeeClient, RecordingTransport]:
    transport = RecordingTransport(handler)
    settings = make_settings(**setting_overrides)
    return SpendeeClient(settings, transport=transport), transport


def make_bundle(
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
    **setting_overrides: Any,
) -> tuple[ServerBundle, RecordingTransport]:
    transport = RecordingTransport(handler or json_handler({"result": []}))
    settings = make_settings(**setting_overrides)
    return build_server(settings, http_transport=transport), transport


async def call_tool(bundle: ServerBundle, name: str, **kwargs: Any) -> dict[str, Any]:
    """Invoke a registered tool the way an MCP client would reach it."""
    tool = await bundle.mcp.get_tool(name)
    return await tool.fn(**kwargs)


@pytest.fixture
def wallets_payload() -> Any:
    return load_fixture("wallets")


@pytest.fixture
def transactions_payload() -> Any:
    return load_fixture("transactions")


@pytest.fixture
def categories_payload() -> Any:
    return load_fixture("categories")


@pytest.fixture
def budgets_payload() -> Any:
    return load_fixture("budgets")


@pytest.fixture
def auth_error_payload() -> Any:
    return load_fixture("auth_error")


@pytest.fixture
def body_error_payload() -> Any:
    """Verbatim HTTP 200 error envelope observed from the live API (2026-07-30)."""
    return load_fixture("body_error")

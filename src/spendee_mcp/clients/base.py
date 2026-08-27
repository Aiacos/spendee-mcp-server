"""Transport-agnostic async HTTP plumbing: timeouts, retries, error mapping, logs.

Subclasses add endpoint knowledge. Nothing here is Spendee-specific.
"""

from __future__ import annotations

import json as jsonlib
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, NoReturn

import httpx
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from ..errors import AuthenticationError, RateLimitError, SchemaError, SpendeeError, TransportError
from ..errors.mapping import is_transient_status, map_body_error, map_http_error
from ..logging_config import get_logger

logger = get_logger(__name__)

#: Bodies larger than this are not parsed further when they are not JSON.
_MAX_TEXT_SNIPPET = 300


@dataclass
class HTTPResult:
    """Outcome of a single HTTP exchange, already parsed."""

    status_code: int
    payload: Any
    elapsed_ms: float
    request_id: str
    headers: Mapping[str, str] = field(default_factory=dict)
    #: Error carried in the body of an HTTP 200 (Spendee's own envelope). Set even
    #: when ``raise_for_status`` is False, so diagnostics can observe it.
    body_error: SpendeeError | None = None

    @property
    def is_success(self) -> bool:
        return 200 <= self.status_code < 300 and self.body_error is None


class _Retryable(Exception):
    """Internal marker wrapping a domain error that is worth retrying."""

    def __init__(self, domain_error: SpendeeError) -> None:
        super().__init__(str(domain_error))
        self.domain_error = domain_error


class BaseAsyncHTTPClient:
    """Async HTTP client with bounded retries and domain error mapping.

    Args:
        base_url: root URL, without trailing slash.
        timeout: total request timeout in seconds.
        retry_attempts: total attempts (1 = no retry).
        retry_backoff: base for exponential backoff between attempts.
        default_headers: merged into every request.
        transport: injectable ``httpx`` transport — used by tests to avoid sockets.
    """

    def __init__(
        self,
        *,
        base_url: str,
        timeout: float = 30.0,
        retry_attempts: int = 3,
        retry_backoff: float = 0.5,
        default_headers: Mapping[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        auth_headers_provider: Callable[[], Awaitable[Mapping[str, str]]] | None = None,
        auth_retry_hook: Callable[[SpendeeError], Awaitable[bool]] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retry_attempts = max(1, retry_attempts)
        self.retry_backoff = retry_backoff
        self._default_headers = dict(default_headers or {})
        self._transport = transport
        # Resolved per request, so a token that is minted (and refreshed) at
        # runtime is never frozen into the session headers.
        self._auth_headers_provider = auth_headers_provider
        # Invoked once per request when the upstream rejects our credentials:
        # returning True means "I refreshed them, the attempt is worth redoing".
        self._auth_retry_hook = auth_retry_hook
        self._client: httpx.AsyncClient | None = None

    # -- lifecycle ----------------------------------------------------------
    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=httpx.Timeout(self.timeout),
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    **self._default_headers,
                },
                transport=self._transport,
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    async def __aenter__(self) -> BaseAsyncHTTPClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    # -- request ------------------------------------------------------------
    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any | None = None,
        raise_for_status: bool = True,
    ) -> HTTPResult:
        """Perform a request with retries, returning a parsed :class:`HTTPResult`.

        Raises a :class:`SpendeeError` subclass on failure unless
        ``raise_for_status`` is False, in which case the result is returned as-is
        (used by diagnostics that need to *observe* a 401 rather than fail on it).
        """
        request_id = uuid.uuid4().hex[:12]
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        attempt_number = 0

        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self.retry_attempts),
                wait=wait_exponential(
                    multiplier=self.retry_backoff, min=self.retry_backoff, max=10
                ),
                # Only the marker is retried: deterministic 4xx must fail fast.
                retry=retry_if_exception_type(_Retryable),
                reraise=True,
            ):
                with attempt:
                    attempt_number = attempt.retry_state.attempt_number
                    return await self._attempt(
                        method=method,
                        path=path,
                        params=clean_params,
                        json_body=json,
                        request_id=request_id,
                        attempt=attempt_number,
                        raise_for_status=raise_for_status,
                    )
        except _Retryable as exc:
            # Retries exhausted: surface the underlying domain error.
            raise exc.domain_error from None
        except RetryError as exc:  # pragma: no cover - reraise=True makes this rare
            inner = exc.last_attempt.exception()
            if isinstance(inner, _Retryable):
                raise inner.domain_error from None
            if isinstance(inner, SpendeeError):
                raise inner from None
            raise TransportError("Spendee request failed after retries") from exc

        raise TransportError("Spendee request produced no response")  # pragma: no cover

    async def _attempt(
        self,
        *,
        method: str,
        path: str,
        params: Mapping[str, Any],
        json_body: Any | None,
        request_id: str,
        attempt: int,
        raise_for_status: bool,
    ) -> HTTPResult:
        # An absolute URL bypasses the session base_url (httpx semantics) — used
        # for the bank-aggregation host, which shares auth but not the hostname.
        url = path if path.startswith(("http://", "https://")) else "/" + path.lstrip("/")
        # Resolved before the timer starts: a sign-in or token refresh is not
        # part of the upstream request's latency.
        auth_headers = (
            dict(await self._auth_headers_provider()) if self._auth_headers_provider else None
        )
        started = time.perf_counter()

        try:
            response = await self.client.request(
                method.upper(),
                url,
                params=dict(params) or None,
                json=json_body,
                headers=auth_headers,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.warning(
                "spendee_request_failed",
                request_id=request_id,
                method=method.upper(),
                path=path,
                attempt=attempt,
                elapsed_ms=round(elapsed_ms, 2),
                reason=type(exc).__name__,
            )
            raise _Retryable(
                TransportError(
                    "Could not reach the Spendee API. Check SPENDEE_BASE_URL and network access.",
                    details={
                        "reason": type(exc).__name__,
                        "path": path,
                        "request_id": request_id,
                    },
                )
            ) from exc

        elapsed_ms = (time.perf_counter() - started) * 1000
        payload = self._parse_body(response, path=path, request_id=request_id)

        logger.info(
            "spendee_request",
            request_id=request_id,
            method=method.upper(),
            path=path,
            status=response.status_code,
            attempt=attempt,
            elapsed_ms=round(elapsed_ms, 2),
            # Values are intentionally omitted; only the shape of the call is logged.
            param_keys=sorted(params.keys()),
            has_body=json_body is not None,
        )

        # Spendee reports failures inside a 200 body, so the envelope is inspected
        # before the status code is trusted.
        body_error = (
            map_body_error(payload, method=method.upper(), path=path, request_id=request_id)
            if 200 <= response.status_code < 300
            else None
        )
        if body_error is not None:
            logger.info(
                "spendee_body_error",
                request_id=request_id,
                path=path,
                error_type=body_error.error_type,
                upstream_service=body_error.details.get("upstream_service"),
            )

        result = HTTPResult(
            status_code=response.status_code,
            payload=payload,
            elapsed_ms=elapsed_ms,
            request_id=request_id,
            headers=dict(response.headers),
            body_error=body_error,
        )

        if result.is_success or not raise_for_status:
            return result

        if body_error is not None:
            if isinstance(body_error, RateLimitError):
                raise _Retryable(body_error)
            await self._fail(body_error, attempt=attempt)

        error = map_http_error(
            response.status_code,
            payload=payload,
            method=method.upper(),
            path=path,
            request_id=request_id,
            retry_after=response.headers.get("Retry-After"),
        )
        if is_transient_status(response.status_code):
            raise _Retryable(error)
        await self._fail(error, attempt=attempt)

    async def _fail(self, error: SpendeeError, *, attempt: int) -> NoReturn:
        """Raise ``error`` — unless refreshed credentials could still save it.

        A rejected token is the one deterministic 4xx worth retrying: the second
        attempt carries a *different* credential, not the same request again. It
        is offered once per request (``attempt == 1``), so a genuinely bad
        credential still fails fast instead of looping.
        """
        if attempt == 1 and self._auth_retry_hook and isinstance(error, AuthenticationError):
            if await self._auth_retry_hook(error):
                raise _Retryable(error)
        raise error

    def _parse_body(self, response: httpx.Response, *, path: str, request_id: str) -> Any:
        """Parse a response body without trusting the Content-Type header."""
        raw = response.content
        if not raw:
            return None
        try:
            return response.json()
        except (ValueError, jsonlib.JSONDecodeError):
            text = response.text.strip()
            if response.is_success:
                logger.warning(
                    "spendee_response_not_json",
                    request_id=request_id,
                    path=path,
                    status=response.status_code,
                    content_type=response.headers.get("content-type"),
                )
                raise SchemaError(
                    "Spendee returned a non-JSON body for a successful request. The endpoint "
                    "path is probably stale or the base URL points at a web page, not the API.",
                    details={
                        "path": path,
                        "status_code": response.status_code,
                        "content_type": response.headers.get("content-type"),
                        "body_snippet": text[:_MAX_TEXT_SNIPPET],
                    },
                ) from None
            return text[:_MAX_TEXT_SNIPPET]


__all__ = ["BaseAsyncHTTPClient", "HTTPResult"]

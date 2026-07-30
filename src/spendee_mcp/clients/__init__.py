"""HTTP access layer.

This package is the **only** place that knows about endpoints, authentication
headers, retries and wire serialisation. Services and tools depend on it, never
the other way round.
"""

from .base import BaseAsyncHTTPClient, HTTPResult
from .spendee_client import ENDPOINTS, Endpoint, SpendeeClient

__all__ = ["BaseAsyncHTTPClient", "HTTPResult", "SpendeeClient", "Endpoint", "ENDPOINTS"]

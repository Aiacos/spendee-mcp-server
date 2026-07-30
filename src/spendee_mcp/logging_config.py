"""Structured logging setup.

Critical constraint: under the ``stdio`` transport, **stdout is the MCP channel**.
Any stray byte written there corrupts the protocol stream, so every log record —
including those from third-party libraries — is forced onto stderr.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

from .utils.redaction import redaction_processor

_configured = False


def configure_logging(level: str = "INFO", log_format: str = "json") -> None:
    """Configure stdlib logging + structlog. Idempotent."""
    global _configured

    numeric_level = getattr(logging, level.upper(), logging.INFO)

    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(logging.Formatter("%(message)s"))

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(numeric_level)

    # httpx logs every request at INFO including the full URL; keep it quiet so
    # query strings never leak into logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    renderer: Any
    if log_format == "console":
        renderer = structlog.dev.ConsoleRenderer(colors=False)
    else:
        renderer = structlog.processors.JSONRenderer(sort_keys=True)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            redaction_processor,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.WriteLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )
    _configured = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a bound logger, configuring defaults on first use."""
    if not _configured:
        configure_logging()
    return structlog.get_logger(name)  # type: ignore[return-value]


__all__ = ["configure_logging", "get_logger"]

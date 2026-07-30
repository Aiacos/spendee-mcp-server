# syntax=docker/dockerfile:1
FROM python:3.11-slim

# Consumed by registries and by home-server dashboards (CasaOS reads the icon and
# description when an app is installed from a compose file).
LABEL org.opencontainers.image.title="Spendee MCP" \
      org.opencontainers.image.description="Unofficial MCP server for Spendee: wallets, categories, transactions and budgets." \
      org.opencontainers.image.source="https://github.com/Aiacos/spendee-mcp-server" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.base.name="docker.io/library/python:3.11-slim"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Unprivileged user; the container never needs root at runtime.
RUN useradd --create-home --shell /usr/sbin/nologin appuser

COPY pyproject.toml README.md LICENSE /app/
COPY src /app/src

RUN pip install --upgrade pip && pip install .

USER appuser

# Import-only check: under the stdio transport there is no port to probe, and
# writing to stdout would corrupt the MCP stream.
HEALTHCHECK --interval=60s --timeout=10s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import spendee_mcp.server, sys; sys.exit(0)"]

CMD ["python", "-m", "spendee_mcp.server"]

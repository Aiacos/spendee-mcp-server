# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

An **unofficial** MCP server for Spendee. Spendee publishes no verifiable public API contract: the
endpoint paths are seeded from the archived `dionysio/spendee` wrapper and **may already be wrong**.
Treat every request/response shape as an assumption, not a fact. The architecture — not the endpoint
list — is the durable part of the project; changes should preserve that.

Two upstream behaviours **verified against the live API (2026-07-30)**:

1. **Failures arrive as `HTTP 200` with an error envelope in the body**, e.g.
   `{"status":"ERROR","error":{"code":5,"message":"Not found"},"service":"api.unauthorized"}`. Never
   add code that infers success from the status code alone — `errors/mapping.py::map_body_error` is
   the second half of the check and `HTTPResult.is_success` requires both. Classification keys on
   `service`, because the `message` on an auth failure is a misleading "Not found".
2. **Auth has two gates**, and the `service` marker says which one you failed:
   `api.unauthorized` = client identity (`Settings.client_headers()`: the web client sends
   `Device-Uuid`, the mobile apps `Api-Uuid`);
   `api.forbidden` = client accepted, user token rejected. Both map to `AuthenticationError` but
   with different remediation text, and `diagnostic_tools._hints()` turns them into next steps.
   The legacy `user-login` REST endpoint is retired at every version; the web app authenticates
   through **Firebase** (project `spendee-app`, public config at `app.spendee.com/firebase-config`,
   email/password sign-in enabled). Verified: api.spendee.com accepts a Firebase ID token as bearer.

`Settings.auth_mode` picks between two credential styles: `static_token` (a captured
`SPENDEE_TOKEN`) and `firebase` (`SPENDEE_EMAIL`/`SPENDEE_PASSWORD` → `clients/firebase_auth.py`,
which signs in and refreshes). Firebase wins when both are set. Because a minted token is refreshed
mid-session, the auth header is resolved **per request** via `BaseAsyncHTTPClient`'s
`auth_headers_provider` — never freeze it into the session defaults. Firebase sign-in by password only works for accounts that have one; for Google/Apple/Facebook
accounts capture a refresh token (`SPENDEE_REFRESH_TOKEN`, via `scripts/capture_token.py`) which
regenerates ID tokens indefinitely. `auth_mode` == firebase covers both.

## Commands

```bash
# Setup (Python 3.11 target; the repo is developed against a 3.11 venv)
uv venv --python 3.11 && uv pip install -e ".[dev]"

# Tests — no sockets, no credentials required
.venv/bin/pytest -q
.venv/bin/pytest tests/test_transaction_tools.py -q                       # one file
.venv/bin/pytest tests/test_spendee_client.py::test_rate_limit_is_retried_then_surfaced  # one test
.venv/bin/pytest -k "flag or redaction" -q                                # by name

# Lint / format (ruff, line-length 100)
.venv/bin/ruff check src tests --fix
.venv/bin/ruff format src tests

# Run locally (stdio; logs go to stderr, stdout is the MCP stream)
.venv/bin/python -m spendee_mcp.server

# Docker
docker build -t spendee-mcp-server:local .
docker compose run --rm -i spendee-mcp              # stdio
docker compose --profile http up spendee-mcp-http   # http, MCP endpoint at /mcp

# CasaOS variant: image-only, http, x-casaos metadata, host port 8770
docker compose -f docker-compose.casaos.yml up -d
```

To smoke-test the real protocol end to end, drive the process as an MCP client:
`fastmcp.Client(StdioTransport(command=".venv/bin/python", args=["-m", "spendee_mcp.server"]))`,
then `list_tools()` / `call_tool(...)`. `call_tool(...).data` is the **whole** envelope, so tool
payloads live at `.data["data"]`.

## Architecture

### Layering is one-directional and enforced by convention

```
tools/  ->  services/  ->  clients/  ->  Spendee HTTP
```

* `clients/` is the only layer that knows URLs, auth headers, retries and serialisation. It returns
  raw decoded payloads and contains no domain logic.
* `services/` owns all interpretation: normalisation, fallbacks, and endpoint composition.
* `tools/` is pure MCP binding — validation, capability gates, envelope shaping. No HTTP, no parsing.

Nothing outside `clients/` raises or catches an `httpx` exception; nothing outside `tools/` builds a
response envelope. Keep it that way when adding features.

### The endpoint registry is the single point of repair

`ENDPOINTS` in `clients/spendee_client.py` maps a logical key to an `Endpoint(path, capability,
method, mutating, destructive)`. When a route drifts, patch it there and nowhere else. All request
body field names are module-level `F_*` constants in the same file, for the same reason. Every
endpoint defaults to **POST** because the observed routes are RPC verbs (`wallet-create-transaction`),
not REST resources — flipping `method` on one `Endpoint` is the whole fix for a 405.

### Capability flags gate *registration*, not invocation

`build_server()` (in `server.py`) only registers write/delete tools when the matching
`SPENDEE_ENABLE_*` flag is on, so a disabled tool is invisible to the agent rather than refused.
`ToolContext.require_capability()` is a second line of defence inside each tool body. Consequences:

* flags are read at startup — **the server must be restarted** after changing one;
* tests assert *absence* from `mcp.list_tools()`, not an error response;
* `mcp.get_tool("missing_name")` returns `None` in this FastMCP version, it does not raise.

### OAuth is a second, unrelated auth layer — don't conflate it with Spendee auth

`auth/oauth.py::SharedSecretOAuthProvider` protects *this server's HTTP endpoint*, not the Spendee
account. It exists because clients with "custom connectors" (Claude.ai) refuse to register a remote
MCP server with no OAuth at all, independent of TLS — confirmed by simulating the exact protocol
sequence a connector performs (discovery → dynamic client registration → PKCE `/authorize` →
`/token` → bearer-authenticated tool call) against a live public endpoint; see `tests/test_oauth.py`
for the same sequence run offline via `httpx.ASGITransport`.

Design constraint that shaped it: Spendee has no OAuth app registry to delegate real identity to
(unlike a Google Workspace MCP server, which can redirect to `accounts.google.com`). So this
subclasses FastMCP's `InMemoryOAuthProvider` — which already implements the OAuth 2.1 wire protocol
correctly — and overrides **only** `authorize()`, deferring code issuance to a self-rendered login
page gated by one shared password (`SPENDEE_MCP_OAUTH_PASSWORD`). Do not "simplify" this by letting
`authorize()` issue a code directly again — that reintroduces `InMemoryOAuthProvider`'s documented
"testing purposes" behavior of auto-approving any registered client, silently disabling the gate.

Off by default (`SPENDEE_MCP_ENABLE_OAUTH`); `Settings` fails closed if enabled without a
`SPENDEE_MCP_PUBLIC_URL` (exact client-facing origin, embedded in discovery metadata — wrong here
breaks the flow for every client, not just some) or a password under 12 characters, and rejects the
combination entirely under `MCP_TRANSPORT=stdio` (nothing to protect there). `http://127.0.0.1`/
`localhost` is the one accepted non-https `public_url` (RFC 8252 §8.3 loopback exception) — that's
what lets tests and local dev exercise the flow without a certificate.

### Error flow

`httpx` failure or non-2xx → `errors/mapping.py` builds a typed domain error → transient statuses
(429/502/503/504) and transport failures are wrapped in the private `_Retryable` marker so tenacity
retries **only** those; deterministic 4xx fail on the first attempt → `tools.tool_handler` converts
any exception (domain, pydantic, unexpected) into the `{"ok": false, "error": {...}}` envelope.
A tool never raises and never returns non-JSON.

### Tolerant normalisation

Upstream payloads are read exclusively through `utils/normalize.py`: `pick()` tries several key
spellings and logs `schema_drift` when none match, `as_list`/`as_mapping` strip unknown envelopes
(`result`/`data`/`items`/...). Rules that repeat across services:

* a record without a usable id is **dropped**, not fatal;
* if a whole list is unreadable, raise `SchemaError` (silence would look like "no data");
* thin acknowledgements from write endpoints are recovered — `create` echoes the request, `update`
  re-reads the resource, `wallet_get` falls back to a filtered `wallet_list` on 404.

### Conventions that are easy to break

* **stdout is the MCP channel.** All logging is forced to stderr in `logging_config.py`; never
  `print()` to stdout, and keep `httpx`'s own logger quiet so URLs don't leak.
* **Amount sign is derived, never accepted.** Write requests take a positive magnitude plus
  `type: expense|income`; the service applies the sign. Rejecting negative input is intentional.
* **`Money` is `Decimal` internally, plain JSON number on the wire** (see `models/common.py`).
* **In `models/transactions.py`, `date` is imported as `date_type`.** A field named `date` shadows
  the type in the class namespace and breaks pydantic's deferred annotation evaluation.
* Secrets reach the process only through env vars; `Settings.safe_summary()` is the loggable view,
  and `utils/redaction.py` runs as a structlog processor over every event.

## Tests

`tests/conftest.py` provides the whole harness: `make_settings(**overrides)` builds hermetic settings
(`_env_file=None`, backoff 0), `RecordingTransport` + `json_handler` / `route_handler` /
`sequence_handler` mock HTTP without sockets, and `call_tool(bundle, name, **kwargs)` invokes a
registered tool the way a client would. `make_bundle()` returns `(ServerBundle, transport)` — assert
on `transport.call_count` to prove that bad input never reached the network.

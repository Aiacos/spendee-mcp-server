# spendee-mcp-server

An **unofficial** [Model Context Protocol](https://modelcontextprotocol.io) server for
[Spendee](https://www.spendee.com/), packaged to run locally in Docker. It exposes wallets,
categories, transactions and budgets as MCP tools that an LLM client (Claude Desktop, Claude Code,
any MCP-compatible agent) can call.

---

## ⚠️ Disclaimer — read this first

* **This project is not affiliated with, endorsed by, or supported by Spendee.**
* Spendee publishes **no stable public API contract** for the routes used here. The endpoint paths
  are seeded from the archived [`dionysio/spendee`](https://github.com/dionysio/spendee) Python
  wrapper (archived June 2024, read-only, and explicit that the API is undocumented and may change
  at any time). **They may already be wrong.**
* You are responsible for complying with Spendee's Terms of Service. Use your own account and your
  own credentials.
* The tools operate on **real financial data**. Write and delete tools are **disabled by default**
  and must be enabled explicitly.

Because the upstream contract is unverifiable, the architecture — not the endpoint list — is the
durable part of this project. Every path lives in one dict, every response is parsed defensively,
and every failure is mapped to a typed, machine-readable error.

### What has actually been observed (2026-07-30)

Probing `https://api.spendee.com` with an invalid token established the following. It is evidence,
not documentation, and may change without notice:

* the host resolves and answers, and `POST /v1/wallet-get-all` is a live route;
* **failures come back as `HTTP 200` with an error envelope in the body**, not as 4xx:
  `{"status":"ERROR","error":{"code":5,"message":"Not found"},"service":"api.unauthorized","result":null}`.
  The `service` marker carries the real reason; the `message` ("Not found" for an auth failure) is
  misleading. This server therefore maps **both** the status code and the body envelope — a
  status-only reading would report an empty wallet list instead of an authentication error;
* the CORS preflight advertises headers beyond `Authorization`: `Api-Uuid`, `Device-Uuid`,
  `Spendee-Platform`, `Spendee-Version`. A real client probably sends some of these. If a valid
  token still yields `api.unauthorized`, that is the next thing to investigate.

---

## Features

| Area | Tools | Default |
|---|---|---|
| Wallets | `spendee_list_wallets`, `spendee_get_wallet` | ✅ enabled |
| Categories | `spendee_list_categories`, `spendee_get_category` | ✅ enabled |
| Transactions (read) | `spendee_list_transactions`, `spendee_get_transaction` | ✅ enabled |
| Transactions (write) | `spendee_create_transaction`, `spendee_update_transaction` | ❌ off |
| Transactions (delete) | `spendee_delete_transaction` | ❌ off |
| Budgets (read) | `spendee_list_budgets` | ✅ enabled |
| Budgets (write) | `spendee_create_budget`, `spendee_update_budget` | ❌ off |
| Budgets (delete) | `spendee_delete_budget` | ❌ off |
| Diagnostics | `spendee_health_check`, `spendee_discover_capabilities` | ✅ enabled |

Other properties:

* **Safe by default** — an agent connected to a default install literally cannot see the write
  tools; they are never registered.
* **Resilient parsing** — missing fields, renamed keys and alternative envelopes degrade to `null`
  instead of failing the call; schema drift is logged.
* **Bounded retries** — only 429/502/503/504 and transport failures are retried, with exponential
  backoff.
* **Structured logs on stderr** — JSON, with automatic redaction of tokens and credential-shaped
  strings. `stdout` is left clean for the MCP stdio stream.

---

## Architecture

```
tools/      MCP binding: schemas, capability gates, JSON envelopes. No HTTP.
services/   Domain logic: normalisation, fallbacks, endpoint composition.
clients/    The only layer that knows URLs, auth, retries, serialisation.
models/     Stable pydantic contracts, deliberately not Spendee's raw shapes.
errors/     Domain exception hierarchy + HTTP→domain mapping.
utils/      Dates, pagination, redaction, tolerant field readers.
```

The dependency arrow points one way only: `tools → services → clients`. Swapping the MCP SDK or the
transport touches `server.py`; swapping the HTTP layer touches `clients/`. Neither touches the other.

```
spendee-mcp-server/
├─ src/spendee_mcp/
│  ├─ server.py            # MCP assembly + entrypoint
│  ├─ config.py            # env-driven settings, capability flags
│  ├─ logging_config.py    # structlog → stderr, redaction processor
│  ├─ models/              # common, wallets, transactions, budgets, categories
│  ├─ clients/             # base (retry/timeout/mapping), spendee_client (ENDPOINTS)
│  ├─ services/            # wallet, transaction, budget, category
│  ├─ tools/               # wallet, transaction, budget, category, diagnostic
│  ├─ errors/              # hierarchy + mapping
│  └─ utils/               # dates, pagination, redaction, normalize
├─ tests/
├─ assets/spendee-icon.png     # app icon (see Credits)
├─ Dockerfile
├─ docker-compose.yml          # local dev: stdio (+ optional http profile)
├─ docker-compose.casaos.yml   # CasaOS install: http + x-casaos metadata
├─ .env.example
└─ pyproject.toml
```

---

## Setup

### 1. Clone and configure

```bash
git clone <your-fork-url> spendee-mcp-server
cd spendee-mcp-server
cp .env.example .env
$EDITOR .env          # set SPENDEE_TOKEN
```

`.env` is git-ignored. Never commit a token.

### 2. Run with Docker (recommended)

```bash
docker compose build
docker compose run --rm -i spendee-mcp     # stdio transport
```

For the HTTP transport (only if your MCP client cannot spawn a process):

```bash
docker compose --profile http up spendee-mcp-http
# MCP endpoint: http://127.0.0.1:8000/mcp — bound to loopback, not the network
```

### 3. Run without Docker

```bash
uv venv --python 3.11 && uv pip install -e ".[dev]"
.venv/bin/python -m spendee_mcp.server
```

### 3b. Install on CasaOS

`docker-compose.casaos.yml` is the CasaOS-ready variant: single service, HTTP transport, no `build:`
and no `env_file:` (CasaOS manages the values from its UI), plus `x-casaos` metadata — title,
bilingual description, category, and the Spendee icon.

```bash
# on the CasaOS host, from a checkout of this repo
docker build -t spendee-mcp-server:local .
```

Then in CasaOS: **App Store → Custom Install → Import**, paste `docker-compose.casaos.yml`, set
`SPENDEE_TOKEN`, and install. The app appears with the Spendee icon; the host port defaults to
**8770** (`SPENDEE_MCP_PORT` overrides it, or edit the mapping in the CasaOS UI — 8000 is a crowded
default on home servers). The MCP endpoint is `http://<casaos-host>:8770/mcp`.

> ⚠️ CasaOS links to apps by LAN address, so this variant publishes the port on **all interfaces**.
> The server has no authentication of its own and holds a Spendee token: run it only on a trusted
> network, leave the write/delete flags off unless you need them, and prefer the stdio compose file
> whenever the MCP client runs on the same machine.

Opening the URL in a browser shows nothing useful — `/mcp` speaks the MCP protocol, not HTML. Point
an MCP client at it instead.

### 4. Verify

Ask your MCP client to call `spendee_health_check`. It tells you, separately, whether the token is
configured, whether the API is reachable, and whether the credentials were accepted.

---

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `SPENDEE_BASE_URL` | `https://api.spendee.com` | **Unverified.** Change this first if everything 404s. |
| `SPENDEE_TOKEN` | _(empty)_ | Required for all data tools. Env var or Docker secret only. |
| `SPENDEE_AUTH_HEADER` | `Authorization` | Configurable because the real scheme is undocumented. |
| `SPENDEE_AUTH_SCHEME` | `Bearer` | Set empty to send a bare token value. |
| `SPENDEE_TIMEOUT_SECONDS` | `30` | Per-request total timeout. |
| `SPENDEE_RETRY_ATTEMPTS` | `3` | Total attempts, transient failures only. |
| `SPENDEE_RETRY_BACKOFF_SECONDS` | `0.5` | Exponential backoff base. |
| `SPENDEE_ENABLE_WRITE_TOOLS` | `false` | Registers create/update tools. |
| `SPENDEE_ENABLE_DELETE_TOOLS` | `false` | Registers delete tools. |
| `SPENDEE_ENABLE_BUDGET_TOOLS` | `true` | Gates the whole budget group. |
| `MCP_TRANSPORT` | `stdio` | `stdio` \| `http` \| `sse`. |
| `MCP_HTTP_HOST` / `MCP_HTTP_PORT` | `0.0.0.0` / `8000` | Only used by non-stdio transports. |
| `LOG_LEVEL` | `INFO` | Standard Python levels. |
| `LOG_FORMAT` | `json` | `json` \| `console`. Always written to stderr. |

Flags are read at startup: **restart the server after changing one.**

### Authentication caveat

Spendee's public surface suggests OAuth-style authentication, but no usable flow is documented in
material that could be verified for this project. This server therefore supports a single
pre-obtained token, with a configurable header name and scheme. Adding OAuth means extending
`clients/spendee_client.py` only — the MCP layer does not need to change.

---

## Using it from an MCP client

### Claude Desktop / Claude Code (`claude_desktop_config.json` or `.mcp.json`)

Docker, stdio:

```json
{
  "mcpServers": {
    "spendee": {
      "command": "docker",
      "args": [
        "run", "--rm", "-i",
        "--env-file", "/absolute/path/to/spendee-mcp-server/.env",
        "spendee-mcp-server:local"
      ]
    }
  }
}
```

Local Python, stdio:

```json
{
  "mcpServers": {
    "spendee": {
      "command": "/absolute/path/to/spendee-mcp-server/.venv/bin/python",
      "args": ["-m", "spendee_mcp.server"],
      "env": { "SPENDEE_TOKEN": "..." }
    }
  }
}
```

### Example calls

```jsonc
// spendee_list_wallets  →
{
  "ok": true,
  "data": [
    { "id": "w_1", "name": "Cash", "currency": "EUR", "balance": 1250.75 }
  ],
  "meta": { "source": "spendee", "count": 1, "capabilities": ["wallets:read", "..."] }
}

// spendee_list_transactions {"wallet_id": "w_1", "from_date": "2026-07-01", "limit": 2}
{
  "ok": true,
  "data": [
    {
      "id": "t_1", "wallet_id": "w_1", "amount": -12.5, "currency": "EUR",
      "type": "expense", "date": "2026-07-02T10:15:00Z",
      "category_id": "c_1", "category_name": "Groceries", "note": "Market"
    }
  ],
  "meta": {
    "source": "spendee", "count": 1, "capabilities": ["transactions:read"],
    "wallet_id": "w_1",
    "pagination": { "limit": 2, "offset": 0, "returned": 1, "has_more": false, "next_offset": null }
  }
}

// spendee_create_transaction (requires SPENDEE_ENABLE_WRITE_TOOLS=true)
// {"wallet_id":"w_1","amount":12.5,"type":"expense","date":"2026-07-30","category_id":"c_1"}
// Note: pass a POSITIVE amount; the sign comes from `type`.

// Any failure → (this is a real response, from a live call with an invalid token)
{
  "ok": false,
  "error": {
    "type": "authentication_error",
    "message": "Spendee rejected the credentials (HTTP 200 with an error envelope). Check SPENDEE_TOKEN, SPENDEE_AUTH_HEADER and SPENDEE_AUTH_SCHEME.",
    "details": {
      "status_code": 200, "upstream_status": "ERROR", "method": "POST",
      "path": "v1/wallet-get-all", "request_id": "0af2ed15ec02",
      "upstream_service": "api.unauthorized", "upstream_code": 5,
      "upstream_message": "Not found"
    }
  },
  "meta": { "source": "spendee", "tool": "spendee_list_wallets" }
}
```

Error `type` values: `configuration_error`, `capability_disabled`, `validation_error`,
`authentication_error`, `authorization_error`, `not_found_error`, `rate_limit_error`,
`upstream_error`, `transport_error`, `schema_error`, `spendee_error`.

---

## Troubleshooting

**Everything returns `authentication_error` with `upstream_service: api.unauthorized`.**
This is the live API's actual rejection (delivered as HTTP 200 — see *What has actually been
observed*). The token is missing, expired, sent under the wrong header, or the request is missing
headers a real Spendee client sends. In order: check `SPENDEE_TOKEN`; try
`SPENDEE_AUTH_HEADER=X-Token` with `SPENDEE_AUTH_SCHEME=` (empty); then investigate the
`Api-Uuid` / `Device-Uuid` / `Spendee-Platform` / `Spendee-Version` headers the API advertises.

**Everything returns `not_found_error` (404).**
The endpoint paths have drifted, or `SPENDEE_BASE_URL` is wrong. Every path lives in `ENDPOINTS` in
`src/spendee_mcp/clients/spendee_client.py` — patch it there and restart. Call
`spendee_discover_capabilities` with `probe_endpoints=true` to see which routes still answer.
Note that a *stale path* and a *bad token* can look alike: the API answers an auth failure with the
message "Not found", so trust `upstream_service` over `upstream_message`.

**A tool returns an empty list and you expected data.**
Check `meta` and `spendee_health_check` first. This server treats Spendee's HTTP-200 error envelope
as an error precisely so that "not authenticated" never masquerades as "no records", but a genuinely
empty wallet looks the same as a wallet whose payload shape drifted — the logs carry a
`schema_drift` event in the latter case.

**`schema_error` on a successful request.**
Spendee returned something that is not JSON — usually an HTML page, meaning the base URL points at
the website rather than the API.

**`rate_limit_error` (429).**
Requests are retried with exponential backoff and then surfaced. Lower the call frequency; a
`retry_after` value is included in `details` when Spendee sends one.

**A tool I expect is missing.**
It is gated. Call `spendee_discover_capabilities` to see `flags` and `enabled_tools`, set the
matching `SPENDEE_ENABLE_*` variable, and restart.

**`transport_error`.**
DNS, TLS or network egress. From Docker, confirm the container can reach the internet.

**Amounts have the wrong sign.**
`spendee_create_transaction` takes a positive magnitude plus `type`. Passing a negative amount is
rejected by validation, by design.

---

## Development

```bash
uv pip install -e ".[dev]"
.venv/bin/pytest -q          # unit + fixture-driven tests
.venv/bin/ruff check src tests
```

Tests use `httpx.MockTransport`, so the suite never opens a socket and needs no credentials.

---

## Roadmap

* Identify the auth handshake a real client performs (`Api-Uuid`, `Device-Uuid`,
  `Spendee-Platform`, `Spendee-Version`) and support it as an alternative to a static token.
* Endpoint auto-discovery and a persisted "last known good" route map.
* Transfers and recurring-transaction templates.
* Richer read-only mode: aggregate analytics tools (spend by category, monthly summaries).
* Optional response caching for wallets and categories.
* Multi-arch image published to a registry, so CasaOS can pull instead of building locally.

---

## Credits

The app icon (`assets/spendee-icon.png`, and the URL referenced by the CasaOS metadata) is
Spendee's own logo, used solely to identify which service this unofficial integration talks to. It
is the property of Spendee and is not covered by this project's licence.

---

## License

MIT — see [LICENSE](LICENSE).

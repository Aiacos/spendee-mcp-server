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
* the API gates requests on **client identity** before credentials. Bisecting the headers it
  advertises (`Api-Uuid`, `Device-Uuid`, `Spendee-Platform`, `Spendee-Version`) against
  `POST /v1/wallet-get-all` with no token:

  | headers sent | `service` in the reply |
  |---|---|
  | none | `api.unauthorized` — "Not found" |
  | `Api-Uuid` only | `api.forbidden` — "Not permitted" |
  | `Device-Uuid` only | `api.an-authentication-exception-occurred` |
  | `Spendee-Platform` and/or `Spendee-Version` only | `api.unauthorized` (no effect) |

  So the client-identity headers put the request on different code paths, and the same flip happens
  on a deliberately bogus path — the gate is about the client, not about route recognition. Note
  that **the web client sends `Device-Uuid`, `Spendee-Platform`, `Spendee-Version` and
  `Authorization`, and no `Api-Uuid` at all** (its bundle defines exactly those four header names),
  so `Api-Uuid` appears to belong to the mobile clients. Capture whichever your session actually
  sends; this server omits the ones you leave unset;
* the web app authenticates through **Firebase** (project `spendee-app`; its public config is served
  at <https://app.spendee.com/firebase-config>), and Firebase email/password sign-in is enabled for
  that project. The legacy `user-login` constant still sits in the bundle but the server rejects it,
  i.e. it is dead code;
* **the REST login endpoints are retired.** `POST /v1.4|1.5|1.6|1.7|1.8|1.9/user-login` all answer
  *"The endpoint version is no longer supported."*, and `/v2*/user-login` is a hard 404. There is no
  email/password login left on this API — see *How to obtain a token* below.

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
| Bank logins (read) | `spendee_list_bank_logins` | ✅ enabled |
| Bank sync | `spendee_sync_bank_login` | ❌ off |
| Diagnostics | `spendee_health_check`, `spendee_discover_capabilities` | ✅ enabled |

`spendee_sync_bank_login` is the web app's **"Sync account"** button: it queues a refresh of a
bank-linked wallet at Spendee's aggregator (`api2.spendee.com`, verified live 2026-08-26). The
refresh is asynchronous on Spendee's side — new transactions appear once the bank answers. A result
of `action_required` means the bank wants an interactive re-authentication (PSD2) that only you can
complete at the returned URL; `started` means the sync is queued. Called with no `login_id`, it
refreshes every login the aggregator currently allows. Enable it with
`SPENDEE_ENABLE_SYNC_TOOLS=true`.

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
$EDITOR .env          # set SPENDEE_TOKEN and SPENDEE_API_UUID
```

`.env` is git-ignored. Never commit a token.

### Authentication: two options

There is no Spendee login endpoint left to call — every `user-login` route is retired. But the web
app authenticates through **Firebase**, and that *is* scriptable. So you have a choice:

| | Option A — capture a token | Option B — let the server log in |
|---|---|---|
| Setup | copy headers from your browser | set `SPENDEE_EMAIL` + `SPENDEE_PASSWORD` |
| Expiry | re-capture roughly hourly | handled automatically |
| Works with Google/Apple/Facebook sign-in | ✅ yes | ❌ no — those accounts have no password |
| Stores your password | no | **yes**, in the environment |

Option B is the convenient one, but it only works for accounts that have a password, and the
container then holds that password. Option A works for every account and never stores it.

#### Which one can your account use?

An account created with "Sign in with Google/Apple/Facebook" has **no password**, so Option B cannot
authenticate it. Check in one command:

```bash
KEY=$(curl -s https://app.spendee.com/firebase-config \
      | python3 -c 'import sys,json;print(json.load(sys.stdin)["config"]["apiKey"])')
curl -s -X POST "https://identitytoolkit.googleapis.com/v1/accounts:createAuthUri?key=$KEY" \
     -H 'Content-Type: application/json' \
     -d '{"identifier":"YOUR@EMAIL","continueUri":"https://app.spendee.com"}'
```

`"signinMethods":["password"]` → Option B works. `["google.com"]` (or `apple.com`, `facebook.com`) →
use Option C below (or add a password to your Spendee account first).

#### Option C — capture a refresh token (works for social-login accounts)

An account created with Google/Apple/Facebook has no password, but its browser session still holds a
Firebase **refresh token**, and that regenerates ID tokens forever. Capture it once, run unattended
after that. If you are signed in to <https://app.spendee.com> in Firefox:

```bash
uv pip install -e ".[capture]"          # brings in cramjam
python scripts/capture_token.py         # reads the logged-in profile, writes .env
```

It fills `SPENDEE_REFRESH_TOKEN` (plus `SPENDEE_TOKEN` and `SPENDEE_DEVICE_UUID`) and `chmod 600`s
the file. Pass `--print` to inspect without writing, `--profile PATH` for a specific Firefox
profile. The server then mints and refreshes ID tokens on its own; when the refresh token is finally
revoked, re-run the script. Firefox only (Chromium's store is LevelDB, not handled). No password is
read or stored.

> Verified end to end on a real Google-login account (2026-07-30): the capture, the Firebase
> refresh, and `api.spendee.com` accepting the minted ID token as its bearer all work — which also
> settles the "unverified link" noted below.

#### Option B — Firebase sign-in

```env
SPENDEE_EMAIL=you@example.com
SPENDEE_PASSWORD=your-spendee-password
```

That is all. The server signs in on startup, caches the ID token, and refreshes it two minutes
before expiry; if the refresh token is ever revoked it silently signs in again. The Firebase API key
is discovered from `app.spendee.com/firebase-config` (it is a public web key), or pin it with
`SPENDEE_FIREBASE_API_KEY`. When both a token and login credentials are set, **sign-in wins**.

Failures are named rather than generic: a social-only account is reported as
*"This Spendee account signs in with google.com — it has no password"*, a wrong password as
*"Check SPENDEE_PASSWORD"*.

> Verified (2026-07-30): `api.spendee.com` accepts a Firebase ID token as its bearer — a real
> account returned its wallets. `spendee_health_check` confirms it for your own setup.

#### Option A — capture a token

Copy the credentials your own authenticated session already uses:

1. Sign in to the Spendee web app at <https://app.spendee.com> with your normal account.
2. Open your browser's developer tools (`F12`) → **Network** tab, and enable "Preserve log".
3. Do something that loads data — switch wallet, open the transaction list. You will see requests to
   `api.spendee.com`.
4. Click one, open **Request Headers**, and copy:

   | Header | Goes into | Present in a web session? |
   |---|---|---|
   | `Authorization` | `SPENDEE_TOKEN` (the value **after** `Bearer `) | yes |
   | `Device-Uuid` | `SPENDEE_DEVICE_UUID` | yes |
   | `Spendee-Platform` | `SPENDEE_PLATFORM` | yes (e.g. `WEB`) |
   | `Spendee-Version` | `SPENDEE_VERSION` | yes |
   | `Api-Uuid` | `SPENDEE_API_UUID` | **no** — mobile clients only; skip it |

   If the header is named differently — say `X-Token` — set `SPENDEE_AUTH_HEADER=X-Token` and
   `SPENDEE_AUTH_SCHEME=` (empty), which is exactly why those two knobs exist.
5. Restart the server and run `spendee_health_check`. Its `hints` tell you which gate you are stuck
   at: `api.unauthorized` means the `Api-Uuid` is missing or unknown, `api.forbidden` means the
   client was accepted but the token was not.

Notes and caveats:

* **Tokens expire.** When calls start failing with `api.forbidden`, repeat the capture — or switch
  to Option B, which refreshes for you.
* These are your real credentials to your real account: keep them in `.env` (git-ignored) or a
  Docker secret, never in the compose file or a commit.
* Doing this on your own account is between you and Spendee's Terms of Service. Read them.
* If the web app is unavailable to you, the same values can be captured from the mobile app with an
  HTTPS-inspecting proxy, but that is a heavier setup and is not covered here.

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

Then either import `docker-compose.casaos.yml` via **App Store → Custom Install → Import** in the UI,
or install from the CLI:

```bash
casaos-cli app-management install -f docker-compose.casaos.yml
```

Both paths store the compose under `/var/lib/casaos/apps/<appid>/` and let you edit every value from
the CasaOS UI. To keep the file in this checkout instead — handy when the values are version-tracked
elsewhere, and it is how this deployment runs — fill the credentials in and start it yourself, but
put it **in a directory of its own, named `docker-compose.yml`**:

```bash
mkdir -p casaos && cp docker-compose.casaos.yml casaos/docker-compose.yml
# fill in SPENDEE_REFRESH_TOKEN etc., then:
docker compose -f casaos/docker-compose.yml up -d
```

CasaOS resolves an app's metadata from `docker-compose.yml` in the compose project's *working
directory*, not from the path given to `-f`. Run it from this repo's root and CasaOS reads the stdio
`docker-compose.yml` sitting there, finds no `x-casaos`, and lists the app as *not a CasaOS compose
app* — no tile, no icon, no managed start/stop.

The app appears as **Spendee MCP** with the Spendee icon. Set `SPENDEE_REFRESH_TOKEN` (from
`scripts/capture_token.py`) or `SPENDEE_TOKEN`. The host port defaults to **8770** (`SPENDEE_MCP_PORT`
overrides it — 8000 is a crowded default on home servers). The MCP endpoint is
`http://<casaos-host>:8770/mcp`. The tile's icon comes from `labels.icon` / `x-casaos.icon`; point
it at a locally hosted copy of `assets/spendee-icon.png` (e.g. under `/var/lib/casaos/www/`) if you
would rather not fetch it from spendee.com at render time.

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
| `SPENDEE_BASE_URL` | `https://api.spendee.com` | Verified reachable. Change if the API moves. |
| `SPENDEE_BANK_API_URL` | `https://api2.spendee.com` | Bank-aggregation host (bank logins, sync). |
| `SPENDEE_TOKEN` | _(empty)_ | Option A: captured token. Env var or Docker secret only. |
| `SPENDEE_EMAIL` | _(empty)_ | Option B: with the password, signs in through Firebase. |
| `SPENDEE_PASSWORD` | _(empty)_ | Option B. Password accounts only, not social sign-in. |
| `SPENDEE_FIREBASE_API_KEY` | _(discovered)_ | Public web key; fetched from Spendee when empty. |
| `SPENDEE_STATE_DIR` | _(empty)_ | Directory keeping authentication alive across restarts. See *Staying authenticated* below. |
| `SPENDEE_AUTH_HEADER` | `Authorization` | Configurable because the real scheme is undocumented. |
| `SPENDEE_AUTH_SCHEME` | `Bearer` | Set empty to send a bare token value. |
| `SPENDEE_DEVICE_UUID` | _(empty)_ | Device id from your session. What the web client sends. |
| `SPENDEE_PLATFORM` | _(empty)_ | e.g. `WEB`, `android`. Sent only when set. |
| `SPENDEE_VERSION` | _(empty)_ | Client app version. Sent only when set. |
| `SPENDEE_API_UUID` | _(empty)_ | Mobile-client id. Absent from web sessions; leave empty then. |
| `SPENDEE_TIMEOUT_SECONDS` | `30` | Per-request total timeout. |
| `SPENDEE_RETRY_ATTEMPTS` | `3` | Total attempts, transient failures only. |
| `SPENDEE_RETRY_BACKOFF_SECONDS` | `0.5` | Exponential backoff base. |
| `SPENDEE_ENABLE_WRITE_TOOLS` | `false` | Registers create/update tools. |
| `SPENDEE_ENABLE_DELETE_TOOLS` | `false` | Registers delete tools. |
| `SPENDEE_ENABLE_BUDGET_TOOLS` | `true` | Gates the whole budget group. |
| `SPENDEE_ENABLE_SYNC_TOOLS` | `false` | Registers the bank-sync trigger tool. |
| `MCP_TRANSPORT` | `stdio` | `stdio` \| `http` \| `sse`. |
| `MCP_HTTP_HOST` / `MCP_HTTP_PORT` | `0.0.0.0` / `8000` | Only used by non-stdio transports. |
| `SPENDEE_MCP_ENABLE_OAUTH` | `false` | See *OAuth 2.1* below. Only matters for `MCP_TRANSPORT=http`. |
| `SPENDEE_MCP_OAUTH_PASSWORD` | _(empty)_ | Required when OAuth is enabled. ≥12 characters. |
| `SPENDEE_MCP_PUBLIC_URL` | _(empty)_ | Required when OAuth is enabled. Exact `https://` client-facing URL. |
| `LOG_LEVEL` | `INFO` | Standard Python levels. |
| `LOG_FORMAT` | `json` | `json` \| `console`. Always written to stderr. |

Flags are read at startup: **restart the server after changing one.**

### Staying authenticated (`SPENDEE_STATE_DIR`)

An ID token lives an hour and is refreshed automatically, so in a long-running process
authentication does not expire. Three things could still end it, and each is handled:

1. **Google rotates the refresh token.** The rotated value exists only in the running process, so a
   restart used to fall back to the older captured `SPENDEE_REFRESH_TOKEN`. With `SPENDEE_STATE_DIR`
   set, the newest token is written to `firebase_session.json` (mode `0600`) as soon as it is issued
   and reused on the next start. The configured value stays as a fallback: paste a freshly captured
   token into the environment and it is tried automatically when the stored one is refused.
2. **Spendee rejects a token this server still considers valid** (a revoked session, clock skew).
   The call is not failed: the ID token is discarded, a new one minted, and the request retried
   once — after that a genuine credential failure still fails fast.
3. **The OAuth layer forgets its clients on restart.** FastMCP keeps registered clients and issued
   tokens in memory, so every restart sent the connector back to the login page. With
   `SPENDEE_STATE_DIR` set, that state is mirrored to `oauth_state.json` and restored at startup, so
   an authorized connector stays authorized across updates and reboots.

```env
SPENDEE_STATE_DIR=/state
```

Both compose files already set this and mount a named volume at `/state`; in Docker it must be a
volume, since the container filesystem is read-only. The files hold live credentials — treat the
volume like `.env`, and delete it to force a full re-authentication. Leave the variable empty to
keep everything in memory (the previous behaviour); the server logs `state_not_persisted` at startup
when that is the case.

What this cannot survive: a refresh token that Firebase itself invalidates — changing the account
password, signing out of all devices, or deleting the session. Then re-run `scripts/capture_token.py`.

### Authentication caveat

Authentication happens at two gates: **client identity** (`Device-Uuid` / `Api-Uuid`) and **user
credentials** (`Authorization`). The client headers are always captured from a real session; the
credential half can be either captured or minted through Firebase. Both live entirely in
`clients/` — swapping the scheme again would not touch the MCP layer.

### OAuth 2.1 (for clients that require it)

Some MCP clients that support "custom connectors" — **Claude.ai in particular** — refuse to
register a remote server that has no OAuth at all. This is independent of TLS: a plain HTTPS
endpoint with no auth layer is rejected outright, and the client-side error usually just says the
connector "isn't configured correctly" or "requires OAuth" without elaborating.

Spendee has no OAuth application registry a personal project can enrol in, so there is no
third-party identity provider this server can hand the user off to (unlike, say, a Google Workspace
MCP server, which really can redirect to `accounts.google.com`). What it does instead —
`SPENDEE_MCP_ENABLE_OAUTH=true` — is run a **minimal, self-hosted OAuth 2.1 authorization server**.
It implements the full wire protocol clients expect (discovery metadata, dynamic client
registration, PKCE, token exchange, refresh, revocation), but the only thing it actually protects is
**issuing an authorization code**: that one step is gated behind a single password you choose,
entered once on a login page this server renders itself when a client first connects.

This is explicitly **single-operator auth** — one password, no per-client accounts, no audit trail
beyond the process log — matching a personal Spendee account with one person authorizing their own
client. It is not multi-tenant auth.

Enable it:

```env
MCP_TRANSPORT=http
SPENDEE_MCP_ENABLE_OAUTH=true
SPENDEE_MCP_OAUTH_PASSWORD=choose-a-long-random-password
# The EXACT https:// URL clients reach this server at. Get this wrong and the
# flow breaks for every client — it is embedded in the OAuth discovery metadata.
SPENDEE_MCP_PUBLIC_URL=https://your-public-hostname/
```

`SPENDEE_MCP_PUBLIC_URL` has to be genuinely reachable by the client, not just by you, **on port
443**. This was established the hard way against Claude's connector infrastructure:

* a private LAN IP fails — the cloud-mediated client calls out over the public internet and just
  gets a 502, which looks identical to a broken OAuth setup but has nothing to do with OAuth;
* `tailscale serve` (tailnet-only) fails for the same reason;
* `tailscale funnel` on a non-standard port also fails: Funnel only supports 443, 8443 and 10000,
  and even on a valid one (10000, real certificate, verified reachable from the public internet by
  pinning DNS to Tailscale's ingress) **not a single request ever arrived at the server**;
* a **reverse-proxy hostname on port 443** works. That is what this deployment uses.

The practical lesson: verify reachability from *outside* your own network. Testing from a machine
inside the tailnet resolves the hostname to its internal address and silently takes a different
path than the client will — that blind spot cost several rounds of debugging here.

Once enabled, point your MCP client at `SPENDEE_MCP_PUBLIC_URL` and connect: the client registers
itself automatically (dynamic client registration), redirects you to this server's login page, and
after the password is accepted, the client receives a normal OAuth access token used as the
`Authorization: Bearer` header on every MCP call. No token is issued to anyone who doesn't pass the
login page — this was verified with a full client-simulated round trip against the public endpoint
before shipping, not just checked for a 200 on discovery metadata.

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

**`authentication_error` with `upstream_service: api.unauthorized`.**
You are stuck at the *client identity* gate: the request carries no client header the API
recognises. Set `SPENDEE_DEVICE_UUID` (plus `SPENDEE_PLATFORM` / `SPENDEE_VERSION`) from your
session — or `SPENDEE_API_UUID` if you captured a mobile one. The token is not the problem yet, the
API has not looked at it.

**`authentication_error` with `upstream_service: api.forbidden`.**
The client was accepted and the *credentials* were rejected: `SPENDEE_TOKEN` is missing, expired or
sent under the wrong header. Re-capture the token; if it still fails, try
`SPENDEE_AUTH_HEADER=X-Token` with `SPENDEE_AUTH_SCHEME=` (empty).

`spendee_health_check` prints exactly this diagnosis in its `hints` — start there rather than
guessing.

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

* Social sign-in (Google/Apple/Facebook) without a browser, if an OAuth path can be identified.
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

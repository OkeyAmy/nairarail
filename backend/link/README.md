# B9 — Telegram wallet link

A Telegram user connects Phantom or Solflare to their chat without pasting a
private key or an address. The bot issues a short code, the user signs a fixed
message in the browser, and the server verifies the Ed25519 signature with
PyNaCl before binding the wallet.

Owned paths: `backend/link/**`, `backend/web/**`, `backend/tests/link/**`.
No mainnet, no transaction, no key material leaves the wallet.

## Flow

```
Telegram                         API                          Browser (/link)
   │  POST /v1/link/code           │                                  │
   │  X-Bot-Token: <internal>      │                                  │
   ├──────────────────────────────►│  code, url, expires_at           │
   │◄──────────────────────────────┤                                  │
   │  sends url to the chat        │                                  │
   │                               │  GET /v1/link/status?code=       │
   │                               │◄─────────────────────────────────┤
   │                               │  {linked:false, wallet:null, ...}│
   │                               │                                  │
   │                               │        connect Phantom/Solflare  │
   │                               │        sign "NairaRail link…"    │
   │                               │  POST /v1/link/verify            │
   │                               │◄─────────────────────────────────┤
   │                               │  verify Ed25519, consume code,   │
   │                               │  bind telegram_user_id ↔ wallet  │
   │                               │  {ok, wallet, telegram_user_id}  │
   │                               │─────────────────────────────────►│
   │                               │                                  │  success +
   │                               │                                  │  Return to Telegram
```

### Signed message

Exactly four lines, produced in the browser at signing time:

```
NairaRail link
Code: ABC234XY
Wallet: 7xKX...base58...
Issued: 2026-11-28T12:34:56.789Z
```

The fixed header gives domain separation, the code makes the signature
single-purpose and short-lived, and the wallet line prevents a signature from
being replayed against another address. `Issued` is shape-validated; the code
expiry (10 minutes) is the freshness gate, so a skewed phone clock is harmless.

### Signature encoding

`POST /v1/link/verify` accepts the 64-byte signature as **base64** (what the
bundled page sends) or base58 (what some wallet SDKs expose). The public key is
always base58, decoded to 32 bytes locally.

## API

| Method | Path | Auth | Body / query | Returns |
|---|---|---|---|---|
| POST | `/v1/link/code` | `X-Bot-Token` | `{telegram_user_id}` | `{code, url, expires_at, expires_in}` |
| GET | `/v1/link/status` | none | `?code=` | `{linked, wallet, expired, used}` |
| POST | `/v1/link/verify` | none (code-bound) | `{code, wallet, message, signature}` | `{ok, wallet, telegram_user_id, linked_at}` |
| GET | `/link` | none | `?code=` | mobile HTML page |

`expires_at` is integer Unix seconds. The status route is intentionally safe to
poll; it never returns the Telegram user id. `linked` says the Telegram user
already has a wallet; `used` says this particular code has completed. A fresh
code for an already-linked user still verifies and replaces the wallet.

Errors use the backend shape `{ok:false, code, message}`:

| Code | HTTP | When |
|---|---|---|
| `AUTH` | 401 | missing/wrong `X-Bot-Token` |
| `NOT_CONFIGURED` | 503 | `NR_BOT_INTERNAL_TOKEN` is empty |
| `VALIDATION` | 400 | bad body, wallet, message shape or code format |
| `NOT_FOUND` | 404 | unknown code |
| `CODE_EXPIRED` | 410 | past `expires_at` |
| `CODE_USED` | 409 | replay / already consumed |
| `BAD_SIGNATURE` | 400 | signature does not verify for the wallet |
| `WALLET_MISMATCH` | 400 | message wallet differs from the request wallet |
| `UNAVAILABLE` | 503 | code allocation failed |

A failed signature never consumes the code.

## Storage

Same `NR_DB` as the rest of the backend; only these tables are created:

```sql
link_codes(code TEXT PRIMARY KEY,
           telegram_user_id INTEGER NOT NULL,
           expires_at INTEGER NOT NULL,
           used_at INTEGER)

wallet_links(telegram_user_id INTEGER PRIMARY KEY,
             wallet TEXT NOT NULL,
             created_at TEXT NOT NULL)
```

No table is dropped or migrated. `expires_at` / `used_at` are Unix seconds;
`created_at` is ISO-8601 UTC. Consumption is a conditional `UPDATE ... WHERE
used_at IS NULL AND expires_at > ?`, so two concurrent verifies cannot both win.

If the bot's `telegram_links(telegram_user_id, payer_wallet, created_at)` table
already exists, a successful verify also upserts it (best effort). The bot then
sees the wallet through its existing store with no code change. This module
never creates that table.

## Environment

| Variable | Meaning | Default |
|---|---|---|
| `NR_DB` | SQLite path shared with the API/bot | `backend/var/nairarail.db` |
| `NR_BOT_INTERNAL_TOKEN` | shared secret for `POST /v1/link/code` | empty → endpoint returns 503 |
| `NR_PUBLIC_URL` | public base URL used in the sent link and page API base | `http://127.0.0.1:8790` |
| `NR_TELEGRAM_BOT_USERNAME` | optional; makes “Return to Telegram” open the bot | empty → plain label |

The token is only compared, never logged, echoed or rendered. An empty server
token refuses requests instead of matching an empty header.

## Mounting

The orchestrator owns `backend/server.py`:

```python
from backend.link import install as install_link

install_link(app)  # idempotent; include_router happens once
```

`install(app)` accepts optional overrides for tests — `store=`, `bot_token=`,
`public_url=`, `ttl_seconds=`, `clock=`, `code_length=`. It stores the service
at `app.state.link_service` and sets `app.state.link_mounted`.

If you prefer manual mounting, `from backend.link import router;
app.include_router(router)` works, but then the service is built lazily from the
environment on first request. Use one approach, not both.

## Bot usage

The bot needs to replace its dev-mode `/link <wallet>` with a call like:

```bash
curl -s -X POST "$NR_API_URL/v1/link/code" \
  -H "Content-Type: application/json" \
  -H "X-Bot-Token: $NR_BOT_INTERNAL_TOKEN" \
  -d '{"telegram_user_id": 123456789}'
# {"code":"ABC234XY","url":"https://app.example/link?code=ABC234XY","expires_at":...,"expires_in":600}
```

Then send `url` to the chat. To confirm, `GET /v1/link/status?code=...` or call
the existing `TelegramStore.get(user_id)` (the mirror keeps it in sync).

## Page

`backend/web/link.html` is one file: mobile-first CSS, no framework, no external
assets, no build step. It:

- detects `window.phantom?.solana`, `window.solflare`, `window.solana`;
- offers one button per detected provider, otherwise install links;
- connects, shows the truncated address, signs the exact message;
- base64-encodes the signature and posts to `/v1/link/verify`;
- shows success plus **Return to Telegram**;
- notes when the chat is already linked and lets the user replace the wallet;
- explains no-wallet, cancelled connection, cancelled signature, expired, used,
  invalid and mismatched-signature cases in plain text.

The API base is `NR_PUBLIC_URL`, injected as JSON. If the page is served from
the same origin (the normal case) requests stay relative; a non-loopback
different origin is used absolute. CSP allows only inline style/script and
`connect-src` to the API origin.

## Tests

```bash
python -m pytest backend/tests/link -q
```

Temp SQLite, a freshly generated Ed25519 keypair, `TestClient`, no devnet and no
network. Covered: code creation, bot-token auth and unconfigured mode, status,
successful verify, bad signature, wallet mismatch, malformed message, expiry,
replay, unknown code, store isolation/immutability, Telegram mirror, and the
HTML page.

# NairaRail backend — build contract

This is the shared contract for the backend build. Five agents own disjoint
directories. **Do not edit outside your directory.** Do not commit. Do not touch
`/tmp/mandate-private`, the old research tree, or any mainnet transaction.

Stack: Python 3.12, FastAPI, SQLite, `httpx`, PyNaCl; Node 22 + `@solana/web3.js`
for the chain adapter. Devnet only.

## 1. Directory ownership

| Agent | Owns |
|---|---|
| **B1 Core/API** | `backend/__init__.py`, `backend/config.py`, `backend/core/`, `backend/api/`, `backend/tests/core/`, `backend/tests/api/`, `backend/requirements.txt` |
| **B2 Chain/Desk** | `backend/chain/`, `backend/desk/`, `backend/tests/chain/`, `backend/tests/desk/` |
| **B3 Worker/E2E** | `backend/worker/`, `backend/tests/worker/`, `backend/tests/e2e/`, `backend/scripts/` |
| **B4 Guard SPL** | `programs/mandate/src/`, `programs/mandate/client/`, `programs/mandate/tests/spl/`, `backend/tests/guard/` |
| **B5 Public/Console** | `backend/public/`, `backend/console/`, `backend/tests/public/` |

Shared read-only: `docs/PRODUCT.md`, `docs/PAGES.md`, `docs/ARCHITECTURE.md`,
`reports/feasibility-cngn.md`, `evidence/verify-stack/`.

## 2. Config (B1)

Environment, with dev defaults:

```
NR_CLUSTER=devnet
NR_RPC=https://api.devnet.solana.com
NR_USDC_MINT=4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU
NR_CNGN_MINT=HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg
NR_DESK_KEYPAIR=/tmp/giro-recipient.json
NR_DESK_WALLET=DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u
NR_TEST_PAYER_KEYPAIR=/tmp/giro-test.json
NR_DB=backend/var/nairarail.db
NR_API_HOST=127.0.0.1
NR_API_PORT=8790
NR_CHAIN_PORT=8791
NR_CHAIN_URL=http://127.0.0.1:8791
NR_RATE_NGN_PER_USD=1400
NR_SPREAD_BPS=200
NR_MAX_PAYOUT_USDC=5000000
NR_WEEKLY_CAP_USDC=20000000
NR_DEV_MODE=1
```

Amounts are **integer base units** (6 decimals). Rates are **integer micro**
NGN per USD (`1400_000000`), never floats.

## 3. Domain (B1)

```python
Payee(id, name, wallet, allowlisted, created_at)
Quote(id, payer, payee_id, amount_in_usdc, rate_micro, amount_out_cngn,
      min_out_cngn, fee_usdc, spread_bps, expires_at, desk, status)
Payout(id, quote_id, payer, payee_id, amount_in_usdc, amount_out_cngn,
       status, txid, receipt_id, error_code, created_at, updated_at)
Receipt(id, payout_id, txid, memo_hash, memo, legs, slot, verified)
Rule(id, payer, per_payout_cap_usdc, weekly_cap_usdc, min_rate_micro,
     approval_threshold_usdc, payee_allowlist, expires_at, version, signature)
DeskState(usdc, cngn, rate_micro, spread_bps, max_usdc, paused, updated_at)
```

Payout status: `quoted → built → signed → submitted → settled | failed | held |
unknown`. Never retry `unknown` automatically.

## 4. API (B1)

All `/v1` except health/public.

| Method | Path | Body / query | Returns |
|---|---|---|---|
| GET | `/health` | — | `{ok, cluster, version}` |
| GET | `/v1/config` | — | cluster, mints, desk, dev_mode |
| POST | `/v1/auth/nonce` | `{wallet}` | `{nonce, message, expires_at}` |
| POST | `/v1/auth/verify` | `{wallet, signature, nonce}` | `{token, payer}` |
| GET | `/v1/balances` | `?wallet=` | `{usdc, cngn}` |
| GET/POST | `/v1/payees` | `{name, wallet}` | Payee / list |
| POST | `/v1/quotes` | `{payee_id, amount_in_usdc}` | Quote |
| POST | `/v1/payouts` | `{quote_id, auto_submit?}` | `{payout, unsigned_tx?, receipt?}` |
| POST | `/v1/payouts/{id}/submit` | `{signed_tx}` | `{payout, receipt}` |
| GET | `/v1/payouts` | `?payer=` | list |
| GET | `/v1/payouts/{id}` | — | Payout |
| POST | `/v1/payouts/batch` | `{quote_ids}` | `{batch_id, payouts, unsigned_txs}` |
| GET | `/v1/receipts/{id}` | — | Receipt |
| GET/POST | `/v1/rules` | Rule | Rule / list |
| GET | `/v1/desk/state` | — | DeskState |
| POST | `/v1/desk/quote` | `{amount_in_usdc}` | Quote |
| POST | `/v1/desk/fill` | `{payer, recipient, usdc, cngn, nonce}` | `{unsigned_tx}` |
| GET | `/v1/metrics` | — | counters |
| GET | `/v1/public/receipts/{id}` | — | public receipt |
| GET | `/r/{id}` | — | HTML receipt (B5) |
| GET | `/console` | — | HTML console (B5) |

**Auth.** `POST /v1/auth/nonce` returns a message; the wallet signs it; verify
with Ed25519 (PyNaCl). Issue an opaque bearer token stored in SQLite. In
`NR_DEV_MODE=1`, `X-Dev-Payer: <wallet>` is accepted instead.

**Auto-submit.** In dev mode, `POST /v1/payouts {auto_submit:true}` signs with
`NR_TEST_PAYER_KEYPAIR`, submits, and returns a settled payout + receipt. This is
how the console demonstrates the whole flow without a browser wallet.

## 5. Chain adapter (B2)

Node HTTP service on `NR_CHAIN_PORT`. It owns the desk key and never exposes it.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/health` | — | `{ok, cluster}` |
| GET | `/balances` | `?wallet=` | `{usdc, cngn, sol}` |
| POST | `/build-fill` | `{payer, desk, recipient, usdc, cngn, rate_micro, nonce}` | `{tx_base64, memo, memo_hash, blockhash, last_valid_block_height, legs}` |
| POST | `/submit-fill` | `{tx_base64, sign_payer?}` | `{txid, slot, memo_hash, memo, legs, balances}` |
| POST | `/verify-receipt` | `{txid, memo_hash}` | `{ok, memo, memo_hash, legs, slot}` |

`build-fill` builds one transaction:

1. create desk USDC ATA if missing (payer pays rent);
2. create recipient cNGN ATA if missing (payer pays rent);
3. USDC `TransferChecked` payer → desk;
4. cNGN `TransferChecked` desk → recipient;
5. SPL Memo with the receipt JSON.

The payer is fee payer and signs; the desk is a required signer and co-signs in
`submit-fill`. Use `requireAllSignatures:false` when serializing the unsigned tx.
In dev mode only, `submit-fill` may also sign with `NR_TEST_PAYER_KEYPAIR` when
`sign_payer:true`, so the console can demonstrate the full flow without a wallet.

## 6. Desk (B2)

- `quote(amount_in_usdc)` → rate, spread, amount out, min out, expiry (45 s),
  inventory check, max size.
- `build(payer, recipient, quote)` → chain `/build-fill`.
- `submit(signed_tx)` → chain `/submit-fill`; update inventory and P&L.
- `state()` → USDC/cNGN inventory, rate, paused.
- Refuse if cNGN inventory is short or the desk is paused.
- No custody: the desk only co-signs a transaction that pays it in the same tx.

## 7. Worker (B3)

- `refresh_quotes()` — no-op for fixed rate; keep interface.
- `run_due_rules()` — find schedules, quote, build; hold if the rate is outside
  the payer's min; never auto-retry `unknown`.
- `notify(event)` — log + optional `NR_WEBHOOK_URL`.
- CLI: `python -m backend.worker --once`.
- E2E: `backend/scripts/e2e.py` starts the chain and API (or assumes them),
  creates a payee, quotes, auto-submits a payout, and verifies the receipt.

## 8. Guard SPL vault (B4)

- Add SPL custody to `programs/mandate`:
  - vault token account PDA `[b"vault-token", mandate, mint]`, authority = vault PDA;
  - `deposit_spl`, `execute_spl`, `withdraw_spl` (or a single instruction with a
    mode), same policy checks, `TransferChecked` signed by the vault PDA;
  - destination allowlist checks the token account's owner;
  - per-mint spend tracker already exists.
- Local validator tests: deposit, spend within cap, over-cap DENY, freeze DENY,
  owner withdraw.
- Do not deploy to devnet (needs ~0.63 SOL buffer). If the program ID changes,
  keep the old instructions intact.

## 9. Public/console (B5)

- `GET /r/{id}` — HTML receipt; recompute the memo SHA-256 in Python; show the
  two legs, txid, slot, verified/mismatch.
- `GET /console` — one page: create payee, quote, payout, show receipt. Plain
  HTML/JS, no design system. Calls the API.
- `GET /v1/metrics` — JSON counters (payments, volume, failures).
- Tests with a fixture receipt.

## 10. Error codes

`VALIDATION`, `AUTH`, `NOT_FOUND`, `PAYEE_NOT_ALLOWED`, `OVER_CAP`,
`INSUFFICIENT_USDC`, `DESK_INVENTORY`, `DESK_PAUSED`, `QUOTE_EXPIRED`,
`RATE_TOO_LOW`, `CHAIN_ERROR`, `SIMULATION_FAILED`, `UNKNOWN_OUTCOME`,
`RATE_UNAVAILABLE` (503), `REDEMPTION_COMING_SOON` (501), `NOT_CONFIGURED` (503).

Every error: `{ok:false, code, message, detail?}`. No stack traces to clients.

## 11. Non-goals

- No frontend design work; the console is a test harness.
- No mainnet.
- No real fiat redemption.
- No new token issuance.
- No changes to the old research tree.

---

## 12. Telegram layer (B6)

Owns `backend/telegram/**`, `backend/tests/telegram/**`.

- Raw Bot API via `httpx` (no heavy framework), long polling.
- `NR_TELEGRAM_BOT_TOKEN`, `NR_API_URL`, `NR_DEV_MODE`.
- Identity: `telegram_links(telegram_user_id, payer_wallet, created_at)`.
- Commands:
  - `/start` — welcome, link instructions.
  - `/link <wallet>` — link a payer wallet (dev mode; SIWS later).
  - `/rate` — current USDC→NGN quote.
  - `/pay <amount> [payee]` — quote; inline **Confirm**, **Refresh**, **Cancel**.
  - `/payday` — saved payees and amounts; one confirm.
  - `/status` — last payout status.
  - `/receipt` — last receipt link.
  - `/rules` — limits; `/pause`, `/resume`, `/revoke`.
  - `/help`.
- Inline callback data: `pay:<quote_id>`, `refresh:<quote_id>`, `cancel:<quote_id>`.
- Quote expiry: edit the message, no money moved.
- Notifications: `notify(event)` formats `payout.settled`, `payout.failed`, `payout.held`, `quote.expired`.
- Security: only the linked Telegram user can act; per-user rate limit; no keys; no mainnet.
- Tests with a fake Bot API client: command parsing, link, quote, pay, callback, expiry, notification text.

## 13. Integrations (B7)

Owns `backend/integrations/**`, `backend/tests/integrations/**`.

- `rates.py` — `RateSource` interface; fixed config source; optional Jupiter mainnet read-only USDC→cNGN quote; cache TTL; staleness guard; fallback; integer micro rates.
- `redemption.py` — `RedemptionProvider` interface; `DisabledProvider` returns `REDEMPTION_COMING_SOON`; documents the issuer API + KYC boundary. Never fake a bank payout.
- `events.py` — in-process event bus; event types `quote.created`, `quote.expired`, `payout.built`, `payout.settled`, `payout.failed`, `payout.held`, `desk.low_inventory`; idempotent event ids; optional webhook dispatcher.
- `notify.py` — notification port: log, webhook, Telegram sink (B6 can register).
- Tests: rate fallback/staleness, disabled redemption, event delivery, webhook retry/no-duplicate.

## 14. Ops, admin, security, deploy (B8)

Owns `backend/admin/**`, `backend/ops/**`, `backend/server.py`, `deploy/**`, `backend/tests/admin/**`, `backend/tests/ops/**`.

- `backend/server.py` — imports B1's FastAPI app, installs middleware, mounts the admin router, exposes `app` for `uvicorn backend.server:app`. Do not edit `backend/api/**`.
- `backend/admin/router.py` — `GET /v1/admin/health`, `GET /v1/admin/desk`, `POST /v1/admin/desk/pause`, `POST /v1/admin/desk/resume`, `GET /v1/admin/audit`; protected by `NR_ADMIN_TOKEN`.
- `backend/ops/middleware.py` — request id, structured JSON logs, per-IP/token rate limit, idempotency key for `POST /v1/payouts`, audit log.
- `deploy/` — `Dockerfile.api`, `Dockerfile.chain`, `docker-compose.yml` (api, chaind, worker, telegram), `.env.example`, `Makefile` targets `backend-up`, `backend-test`, `e2e`.
- Tests: middleware, rate limit, idempotency, admin auth, audit.
- No real deployment, no secrets committed.

## 15. Missing-layer checklist

| Layer | Owner |
|---|---|
| Config, domain, store, auth | B1 |
| API, validation, errors | B1 |
| Chain adapter, atomic fill | B2 |
| Desk, inventory, quotes | B2 |
| Worker, schedules, held/unknown | B3 |
| E2E harness | B3 |
| SPL vault guard | B4 |
| Receipt page, console, metrics | B5 |
| Telegram bot | B6 |
| Rate source, redemption adapter, events | B7 |
| Admin, rate limit, idempotency, audit, deploy | B8 |
| Integration + full-stack run | orchestrator after B1–B8 |

---

## 16. Wallet link (B9)

Owns `backend/link/**`, `backend/web/**`, `backend/tests/link/**`.

- `POST /v1/link/code` — bot-authenticated (`X-Bot-Token` = `NR_BOT_INTERNAL_TOKEN`), body `{telegram_user_id}` → `{code, url, expires_at}`. Code is 6-8 chars, single-use, 10 min.
- `GET /v1/link/status?code=` → `{linked, wallet}`.
- `POST /v1/link/verify` — `{code, wallet, message, signature}`; verify Ed25519 (PyNaCl), bind `telegram_user_id` to wallet in `wallet_links`.
- `GET /link?code=` — plain HTML page: Phantom/Solflare connect, sign the message, POST verify, show success and "return to Telegram".
- `GET /pay?quote_id=` — optional: connect wallet, build a payout, sign, submit, show the receipt.
- Tables: `link_codes`, `wallet_links` in `NR_DB`.
- Provide `router` and `install(app)`; the orchestrator mounts it. Do not edit `backend/server.py`.

## 17. Vault mode (B11)

Owns `backend/chain/**`, `backend/desk/**`, `backend/tests/chain/**`, `backend/tests/desk/**`.

- `NR_AGENT_MODE=payer|vault` (default `payer`).
- Vault mode config: `NR_MANDATE`, `NR_AGENT_KEYPAIR`, `NR_VAULT_TOKEN`, `NR_TRACKER`, `NR_ATTESTATION`, `NR_OWNER`, `NR_MANDATE_POLICY_VERSION` (or read on chain).
- `POST /build-fill {mode:"vault"}` builds one transaction: `execute_spl` (agent signs) + cNGN `TransferChecked` (desk signs) + memo. The agent key is server-side; the payer does not sign.
- `POST /submit-fill` signs agent + desk and submits; returns `UNKNOWN_OUTCOME` + txid on post-send read failure.
- Test on devnet: fund the vault with 0.1 USDC, run 0.1 USDC → 140 cNGN, verify both legs and the memo.

---

## 18. Conversational agent (B14 + B15)

`POST /v1/chat` — authenticated payer (SIWS bearer or bot service auth).

```json
{ "message": "pay Ada 0.1 and cap me at 2 per payout, 10 per week",
  "conversation_id": "optional" }
```

Response:

```json
{ "ok": true, "conversation_id": "conv_...", "reply": "…",
  "action": null | {
    "type": "quote" | "pay" | "set_rules" | "pause" | "resume",
    "payee_id": "…", "amount_usdc": "0.1",
    "per_payout_cap_usdc": "2", "weekly_cap_usdc": "10",
    "min_rate_micro": 0, "approval_threshold_usdc": 0,
    "expires_at": null
  },
  "model": "gemini-…" | null }
```

- The chat **never moves money**. `quote` / `pay` return an action card; the
  client calls `POST /v1/quotes` and the normal payout flow.
- `set_rules` returns a **proposal** built only from numbers the user stated.
  The client shows it, the user confirms, then calls `POST /v1/rules`. No
  defaults, no 5/20.
- `pause` / `resume` are confirmations, then the client calls the rules API.
- Deterministic commands (`rate`, `rules`, `payees`, `receipts`, `help`) answer
  without a model. Model unavailable/quota → typed `MODEL_UNAVAILABLE`, no
  invented action.
- The model gets the payer, rule, payees and rate; it cannot name a new
  destination or move funds.
- Telegram free text and the web chat call the same endpoint.

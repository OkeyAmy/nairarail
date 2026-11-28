# NairaRail

**Pay people in naira, from USDC, on Solana.**

NairaRail is an AI payout agent for the Nigeria corridor. You hold USDC. It
quotes the naira rate, converts, pays your people, and gives both sides a
receipt — inside limits you set.

The recipient receives **cNGN**, the naira stablecoin issued on Solana: an
on-chain token in their wallet, with a transaction both sides can verify.

**Status:** devnet · test funds only · mainnet **coming soon** · no audit.

---

## Proof, on devnet

Every claim below is a real transaction. Click through to Solana Explorer.

### Payer-signed payout

0.1 USDC → **139.990880 cNGN** at the live rate, one atomic transaction with the
receipt memo inside it.

[`3NqekXVyHZRwbYQ18dFAh756Lv95UKm2zGJjhPxtQBDeGS4J4mLAWdGkzsRHch7dN3YK9SeFLM4458gnN7WQZHhb`](https://explorer.solana.com/tx/3NqekXVyHZRwbYQ18dFAh756Lv95UKm2zGJjhPxtQBDeGS4J4mLAWdGkzsRHch7dN3YK9SeFLM4458gnN7WQZHhb?cluster=devnet)

### Autonomous payout — payer absent

The agent signed `execute_spl`; the desk co-signed the naira leg. The mandate
vault spent 0.1 USDC and the recipient received 140 cNGN.

[`3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y`](https://explorer.solana.com/tx/3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y?cluster=devnet)

More detail, including the memo, the legs and the layer results:
[`docs/PROOF.md`](docs/PROOF.md).

---

## The problem

Paying people in Nigeria from a dollar balance still means a bank, a bureau de
change, or a remittance app. The rate is opaque, the fee is hidden, and the
receipt is a screenshot the other side has to trust.

NairaRail turns it into one reviewed motion:

1. **Add the people.** A name and a Solana wallet.
2. **Enter the amount.** USDC in, naira out.
3. **Get a firm quote.** Rate, spread, amount out, minimum received, expiry.
4. **Sign once.** The USDC leg and the cNGN leg settle in the same transaction.
5. **Keep the proof.** Both sides get a receipt with the rate, the legs and the
   transaction.

No custody of the payer's dollars. No “trust the operator.” No screenshot.

---

## How it works

```
Payer (USDC)                 Desk (RFQ)                 Recipient (cNGN)
     │                           │                           │
     │  1. quote                 │                           │
     ├──────────────────────────►│                           │
     │  2. firm quote + expiry   │                           │
     │◄──────────────────────────┤                           │
     │                           │                           │
     │  3. one transaction       │                           │
     ├──────── USDC ────────────►│                           │
     │                           ├──────── cNGN ────────────►│
     │                           │                           │
     └──────── receipt memo in the same transaction ────────►
```

- **Dollar leg:** Circle devnet USDC `4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU`.
- **Naira leg:** cNGN `HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg` (issuer
  deployment, Token-2022).
- **Desk:** a devnet liquidity desk with a firm quote and a co-signature. It is
  the stand-in for a mainnet FX venue.
- **Settlement:** atomic. Either both legs land or neither does.
- **Receipt:** the quote and both legs are written into an SPL Memo in the same
  transaction; the public page recomputes the hash and checks the chain.

The live rate comes from Jupiter (read-only), minus the desk spread. On
2026-11-28: **1,428.478 → 1,399.909 NGN/USD**, so 0.1 USDC delivered
139.990880 cNGN.

---

## Architecture

| Component | Responsibility |
|---|---|
| **Web app** `/app` | SIWS sign-in, payees, quotes, payouts, rules, activity |
| **Telegram** `@NairaRail_bot` | `/connect`, `/rate`, `/pay`, `/payday`, `/rules` |
| **API** | payees, quotes, payouts, receipts, rules, metrics |
| **Desk** | rate + spread, inventory, quote, fill |
| **Chain adapter** | builds and submits the atomic USDC + cNGN transaction |
| **Guard program** | SPL vault with caps, allowlist, freeze, expiry |
| **Receipts** | memo hash, public verification, metrics |

The AI agent operates through the same API and the same guard: it can quote,
choose a due payee, and spend from the vault, but it cannot exceed the rules or
invent a destination.

---

## Rules

The payer sets:

- per-payout cap;
- weekly cap;
- payee allowlist;
- minimum naira rate;
- approval threshold;
- expiry;
- stop now.

The API requires those limits explicitly — there is no 5/20 USDC default. The
**SPL vault** enforces the on-chain caps for USDC: per-transaction cap, rolling
24-hour cap, destination allowlist, approval threshold, freeze, expiry and
velocity. The agent signs `execute_spl`; the payer does not.

Platform ceilings are shown separately as **platform maximum**, never as the
payer's rule.

---

## Surfaces

| Surface | What it does |
|---|---|
| `/` | landing, live rate, proof |
| `/app` | connect wallet, balances, send, payday, payees, activity, rules |
| `/r/<id>` | public receipt: both legs, memo hash, verification |
| `/payouts/<id>` | shareable statement for a batch |
| `/link?code=…` | wallet-linking page for Telegram |
| Telegram | the same product in chat |
| `/app#agent` · Telegram `/agent` | ask the agent: rate, rules, payees, receipts, “pay Ada 0.1”, “cap 2 per payout, 10 per week” |
| `/console` | local dev harness, 404 in production |

---

## Ask the agent

The same conversational agent is in the web and in Telegram:

- Web: `#/agent`
- Telegram: `/agent`, or just type a message

Examples:

```
what is the rate?
show my rules
pay Ada 0.1
cap me at 2 per payout, 10 per week
pause my payouts
show receipts
```

The agent answers with a reply and an **action card**. It does not move money
and does not create a rule. You confirm:

- a quote → the normal sign/submit flow;
- a rule proposal → the rules form, saved only after you confirm;
- pause/resume → a confirmation, then the rule is paused or resumed.

If you do not state your caps, it asks for them. There is no 5/20 default. The
deterministic commands (rate, rules, payees, receipts, help) work even when the
model is unavailable; money actions then return `MODEL_UNAVAILABLE` and nothing
is created.

---

## Security model

- **Wallet auth is a signature.** The web uses SIWS: nonce → `signMessage` →
  bearer token. Typing a wallet is not enough.
- **Telegram links a wallet by signature.** `/connect` opens the web page; the
  signed message binds the Telegram user to that wallet. `/link <wallet>` does
  not exist.
- **The bot uses service auth.** `X-Bot-Token` + `X-Telegram-User` + the linked
  wallet. No `X-Dev-Payer` in production.
- **Dev auth is off by default.** `X-Dev-Payer` requires
  `NR_ALLOW_DEV_AUTH=1`, devnet, and a loopback client.
- **The desk key never reaches the browser.** The chain adapter signs the naira
  leg; the payer signs only the USDC leg (or the vault agent does).
- **No blind retries.** A post-send failure returns `UNKNOWN_OUTCOME` with the
  txid and is never retried automatically.

---

## Quickstart

### Docker (devnet)

```bash
cp deploy/.env.example deploy/.env
# fill NR_ADMIN_TOKEN, NR_BOT_INTERNAL_TOKEN, NR_TELEGRAM_BOT_TOKEN, key paths
mkdir -p deploy/secrets            # desk.json, agent.json, payer.json
docker compose -f deploy/docker-compose.yml --profile prod up -d --build
```

Caddy serves `https://nairarail.okeyamy.xyz` with automatic TLS. See
[`docs/DEPLOY.md`](docs/DEPLOY.md).

### Local

```bash
python3 -m pip install -r backend/requirements.txt

# chain adapter
set -a; . ./.env; set +a
node backend/chain/chaind.mjs

# API + web
uvicorn backend.server:app --host 0.0.0.0 --port 8790

# Telegram
python3 -m backend.telegram
```

Open `http://127.0.0.1:8790/app` (desktop; `localhost` is a secure context for
Phantom) or the HTTPS deployment on mobile.

---

## Environment

| Variable | Purpose |
|---|---|
| `NR_CLUSTER`, `NR_RPC` | devnet cluster and RPC |
| `NR_USDC_MINT`, `NR_CNGN_MINT` | the two assets |
| `NR_RATE_SOURCE` | `jupiter` (live) or `fixed` (fallback) |
| `NR_SPREAD_BPS` | desk spread |
| `NR_DEV_MODE`, `NR_ALLOW_DEV_AUTH` | must be `0` in production |
| `NR_DESK_KEYPAIR`, `NR_AGENT_KEYPAIR` | server-side signers; paths only |
| `NR_MANDATE`, `NR_VAULT_TOKEN`, `NR_TRACKER`, `NR_ATTESTATION` | vault mode |
| `NR_TELEGRAM_BOT_TOKEN`, `NR_BOT_INTERNAL_TOKEN` | bot credentials |
| `NR_ADMIN_TOKEN` | admin API |
| `NR_DB` | SQLite path |

Never commit `.env`, keypairs or the bot token.

---

## Tests

```bash
python3 -m pytest backend/tests -q
# 959 passed, 3 skipped

node --test backend/tests/guard/client-abi.test.mjs
# 7 passed
```

The guard also has 82 native and 36 SPL local-validator tests. The live e2e is
gated by `NR_E2E=1`.

---

## What is not built

- **Mainnet.** Real cNGN liquidity, real USDC, an audit and a licensed desk.
- **Redemption to a bank.** The issuer's merchant API and KYC turn cNGN into
  naira in a Nigerian account.
- **Approval inbox.** Rules and caps work; the held-payout approval endpoint is
  not enabled.
- **Token-2022 display** in third-party wallets is not verified.
- **Hardware TEE / attestation.** Not claimed.

---

## Docs

- [`docs/PRODUCT.md`](docs/PRODUCT.md) — product, user, business, trust.
- [`docs/PAGES.md`](docs/PAGES.md) — every page, state and API.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — components, tokens, atomicity.
- [`docs/PROOF.md`](docs/PROOF.md) — transactions, memo, layer results.
- [`docs/DEPLOY.md`](docs/DEPLOY.md) — domain, DNS, TLS, production env.
- [`docs/COMPLETENESS.md`](docs/COMPLETENESS.md) — acceptance contract.
- [`docs/RENAME.md`](docs/RENAME.md) — names and what must not change.

---

## License

Apache-2.0. See [`LICENSE`](LICENSE).

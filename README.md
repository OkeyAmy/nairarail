# NairaRail

**Pay people in naira, from USDC, on Solana.**

*The corridor is the product.*

NairaRail is an AI payout agent for the Nigeria corridor. You hold USDC. It quotes the naira rate, converts, pays your people, and gives both sides a receipt — inside limits you sign.

The recipient gets **cNGN**, the naira stablecoin issued on Solana. Not a promise, not a spreadsheet: an on-chain token in their wallet, with a transaction both sides can check.

**State:** devnet corridor **proven** · test funds only · mainnet **coming soon** · autonomous vault **proven** · no audit.

> **The proof.** 0.1 devnet USDC → 139.990880 cNGN at the live rate, one atomic transaction with the receipt memo inside it:
> `3NqekXVyHZRwbYQ18dFAh756Lv95UKm2zGJjhPxtQBDeGS4J4mLAWdGkzsRHch7dN3YK9SeFLM4458gnN7WQZHhb`
>
> Autonomous, payer absent: `3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y`

---

## The job

Someone holds dollars and owes people in Nigeria. Today that means a bank, a bureau de change, or a remittance app: a rate you cannot see, a fee you cannot split, and a receipt the other side cannot verify.

NairaRail makes it one motion:

1. **Add the people.** Name and Solana wallet.
2. **Enter the amount.** In USDC or in naira.
3. **Get a quote.** Rate, fee, exactly what arrives, and when it expires.
4. **Sign once.** The payer's USDC leg and the desk's cNGN leg settle in the same transaction.
5. **Both get a receipt.** Rate, both legs, txids, verifiable in the browser.

The agent does the quoting, batching and scheduling. The payer keeps the wallet. The recipient keeps the naira.

---

## What is real today

| Layer | Status | Evidence |
|---|---|---|
| cNGN on Solana devnet | **live** — issuer token, Token-2022, 6 dp | `HfJW…5sg` |
| cNGN faucet | **live** — 5,000 per address / 24h | `26ogq1…quqg` |
| Token-2022 custody | **works** — ATA creation + transfer | `edHpRj…Tqf` |
| Atomic USDC → cNGN fill | **works** — one tx, two legs, two signers | `2xCtrF…sTZ9` |
| Receipt memo inside the fill | **works** — SHA-256 `7c933053…c51438` | same tx |
| Guard caps (native SOL) | **82 tests, 0 failed** | `evidence/A2` |
| SPL vault guard | **deposit / execute / withdraw, 36 tests** | tags 23–25 |
| Autonomous vault spend | **works** — agent signs, payer absent | tx `3TDuQ7…D1y` |
| Web app | **live** — `/app`, SIWS, wallet signing | `backend/webapp` |
| Telegram | **live** — `/connect`, `/rate`, `/pay`, `/payday` | `@NairaRail_bot` |
| Mainnet USDC → cNGN route | **quoted** via Jupiter/Orca | read-only |

## What is coming soon

- **Mainnet.** Real cNGN, real USDC, the Orca cNGN/USDC pool, Jupiter routing. Devnet only for now.
- **Redemption to naira.** The issuer's merchant API and KYC turn cNGN into a bank payout. Not built.
- **Token-2022 display in third-party wallets.** The app reads balances over RPC; Phantom/Solflare rendering of cNGN is not verified.
- **Approval inbox.** Rules and caps work; the held-payout owner-approval endpoint is not enabled.

---

## The corridor

```
Payer wallet (USDC)
      │  5 USDC
      ▼
   Desk (RFQ)  ── firm quote, expiry, min-out
      │  7,000 cNGN
      ▼
Recipient wallet (cNGN)
      │
      └── receipt memo in the same transaction
```

- **Dollar leg:** Circle devnet USDC `4zMM…ncDU` (test funds).
- **Naira leg:** cNGN testnet `HfJW…5sg` (issuer-deployed, test funds).
- **Desk:** a devnet liquidity desk that quotes and co-signs. It is the stand-in for a mainnet FX venue.
- **Settlement:** one transaction. Either both legs land or neither does.
- **Receipt:** the quote and both legs are written into an SPL Memo in the same transaction.

The desk quotes the live Jupiter rate minus the spread: on 2026-11-28, **1,428.478 → 1,399.909 NGN/USD**, so 0.1 USDC delivers **139.990880 cNGN**.

---

## The rules

The payer sets the limits once:

- at most **X USDC per payout**;
- at most **Y USDC per week**;
- only these **payees**;
- never below **Z naira per dollar**;
- ask me above **A USDC**;
- stop now.

The API requires those limits explicitly; the **SPL vault** enforces the on-chain caps for USDC: per-transaction cap, rolling 24-hour cap, destination allowlist, approval threshold, freeze, expiry and velocity. The agent signs `execute_spl`; the payer does not.

---

## Pages

The full page map, states and data are in [`docs/PAGES.md`](docs/PAGES.md).

| Surface | What it is |
|---|---|
| `/` | landing: the job, the rate, the proof |
| `/app` | payer home: balance, rate, payday, recent receipts |
| `/app/send` | amount → payee → quote → sign → done |
| `/app/payday` | many payees, one review, one approval |
| `/app/payees` | saved people and wallets |
| `/app/activity` | every payout and its receipt |
| `/app/rules` | limits, allowlist, schedule, freeze |
| `/r/<id>` | public receipt: verify both legs |
| `/payouts/<id>` | shareable statement for a batch |
| `/desk` | internal: inventory, quotes, fills, P&L |

---

## Docs

- [`docs/PRODUCT.md`](docs/PRODUCT.md) — the product, user, business and trust model.
- [`docs/PAGES.md`](docs/PAGES.md) — every page, state and API.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — components, tokens, atomicity, failure modes.
- [`docs/DEPLOY.md`](docs/DEPLOY.md) — `nairarail.okeyamy.xyz`, DNS, TLS, services, production env.
- [`docs/COMPLETENESS.md`](docs/COMPLETENESS.md) — the acceptance contract and layer matrix.
- [`docs/RENAME.md`](docs/RENAME.md) — names, moves and what must not be renamed.
- [`docs/PROOF.md`](docs/PROOF.md) — the devnet transactions, layers and tokens.

## Repo

| Path | What |
|---|---|
| `backend/` | the product backend: API, chain adapter, desk, worker, Telegram, web |
| `deploy/` | Docker, Caddy, env for `nairarail.okeyamy.xyz` |
| `programs/mandate/` | the guard program (SPL vault included; the folder keeps its deployed account name) |
| `docs/` | product, pages, architecture, deploy, proof |
| `reports/`, `evidence/`, `harness/`, `agents/`, `bin/`, `tests/`, `state/` | research and evidence, not shipped |

---

## Risks, plainly

- **Test funds.** Devnet USDC and testnet cNGN have no value. Nothing here is a real remittance yet.
- **Issuer control.** The cNGN mint has a freeze authority and a permanent delegate. The issuer can freeze or move tokens. That is a trust assumption, not a bug we can fix.
- **Liquidity.** The mainnet cNGN/USDC pool is thin. A large payout moves the rate.
- **Desk trust.** The desk co-signs the naira leg. If it goes down, the payout does not settle. It never holds the payer's USDC after the transaction.
- **Regulation.** Paying people across borders is regulated. A mainnet launch needs licensing or a partner.
- **No audit.** The guard program is unaudited. Do not put real money in it.

---

## Run the proof

Prerequisites: Node 22, a devnet wallet with SOL, devnet USDC (Circle faucet), and test cNGN (cNGN faucet).

```bash
# 1. claim test cNGN to the desk
curl -s -X POST https://faucet.cngn.co/dev/faucet \
  -H 'content-type: application/json' \
  -d '{"address":"<DESK>","chain":"solana"}'

# 2. run the atomic fill
cd evidence/verify-stack
node usdc-cngn-fill.mjs <payer.json> <desk.json> <recipient> 5000000 7000000000
```

The script prints the txid, the memo, the hash and the resulting balances.

---

## License

Apache-2.0. See [`NOTICE`](NOTICE).

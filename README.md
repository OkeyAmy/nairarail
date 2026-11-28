# NairaRail

**Send USDC. Your person in Nigeria gets naira.**

NairaRail is a payout app for paying workers, family or sellers in Nigeria. You
hold USDC. The app converts it to **cNGN** — the Nigerian naira stablecoin — and
sends it straight to their Solana wallet. One signature, one transaction, and a
receipt anyone can check.

> **What is cNGN?**
> cNGN is the Nigerian naira stablecoin, pegged 1:1 to the naira
> (**1 cNGN = ₦1**). It is issued by WrappedCBDC Ltd and runs on Solana.
> Website: **https://www.cngn.co**

**[Open the Telegram bot](https://t.me/NairaRail_bot)** ·
[See a real payout](docs/PROOF.md) ·
[Run it yourself](#run-it)

> Devnet only. Test money. No mainnet yet.

---

## The problem, in one line

Paying someone in Nigeria from a dollar balance means a bank, a bureau de change
or a remittance app: a hidden fee, a rate you cannot see, and a receipt that is
just a screenshot.

NairaRail makes it one reviewed payment: **pick a person → type an amount → see
the rate → sign once**. The recipient gets cNGN in their own wallet, and both
sides get a receipt that proves what happened.

---

## What you get

- **The real rate before you pay.** Live Jupiter rate, the desk spread, the
  amount out, the minimum you will accept, and an expiry.
- **One transaction.** The USDC leg and the cNGN leg settle together. If one
  fails, neither lands.
- **A receipt, not a screenshot.** The receipt lives on Solana. The public page
  recomputes its hash and reads both transfers from the chain.
- **Rules you set.** Per-payout cap, weekly cap, payee allowlist, minimum rate,
  approval threshold, expiry, and a pause button.
- **Autonomy, if you want it.** With an owner-signed vault, the agent can pay a
  due person while you are away — inside the same rules.

---

## How it works

```
You (USDC)                   Desk                        Your person (cNGN)
    │                          │                              │
    │  1. get a rate           │                              │
    ├─────────────────────────►│                              │
    │◄─────────────────────────┤  firm quote + expiry         │
    │                          │                              │
    │  2. sign one transaction │                              │
    ├─────── USDC ────────────►│                              │
    │                          ├─────── cNGN ────────────────►│
    │                          │                              │
    └──── receipt memo in the same transaction ──────────────►
```

- **USDC:** Circle devnet USDC `4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU`
- **cNGN:** `HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg` (issued by
  [WrappedCBDC](https://www.cngn.co), Token-2022 on Solana)
- **Rate:** live from Jupiter, minus the desk spread. On 2026-11-28,
  0.1 USDC paid out 139.990880 cNGN.
- **Atomic:** both legs, or nothing. A payout with an unclear result is never
  retried on its own.

---

## Try it

| Where | What |
|---|---|
| **Telegram** | **[t.me/NairaRail_bot](https://t.me/NairaRail_bot)** — `/connect`, `/rate`, `/pay`, `/payday`, `/rules`, `/agent` |
| **Web app** | `/app` on your own deployment. Production origin `https://nairarail.okeyamy.xyz` (see [`docs/DEPLOY.md`](docs/DEPLOY.md)) |
| **Receipt** | `/r/<id>` — works without an account |
| **On-chain proof** | Two real devnet payouts in [`docs/PROOF.md`](docs/PROOF.md) |

### In Telegram

```
/connect        link your wallet by signature
/rate           current USDC → NGN rate
/pay            pay someone
/payday         quote everyone you paid last time
/rules          caps and limits
/agent          ask in plain English: "pay Ada 0.1"
```

---

## Run it

Needs Python 3.12+, Node 22+, devnet keypairs, and devnet USDC/cNGN. Circle's
USDC faucet is manual; the cNGN faucet gives 5,000 cNGN per address per day.

### Docker

```bash
cp deploy/.env.example deploy/.env      # fill NR_ADMIN_TOKEN and key paths

mkdir -p deploy/secrets                 # desk.json, payer.json
make -f deploy/Makefile backend-up
curl -s localhost:8790/health
```

### Local

```bash
cp .env.example .env                    # edit the keypair paths
python3 -m venv .venv && . .venv/bin/activate
python3 -m pip install -r backend/requirements.txt
(cd programs/mandate/client && npm ci)

set -a; . ./.env; set +a
node backend/chain/chaind.mjs &          # chain adapter, 127.0.0.1:8791
uvicorn backend.server:app --port 8790
```

Open `http://127.0.0.1:8790/app` on desktop. Use HTTPS on a phone so the wallet
can sign.

### Telegram

Use the public bot, or put your own [@BotFather](https://t.me/BotFather) token in
`deploy/.env` as `NR_TELEGRAM_BOT_TOKEN` and run:

```bash
make -f deploy/Makefile telegram-up
```

### Tests

```bash
python3 -m pytest backend/tests -q       # 959 passed, 3 skipped
node --test backend/tests/guard/client-abi.test.mjs
make -C programs/mandate suite           # 82 native + 36 SPL assertions
```

---

## The on-chain vault (`programs/mandate`)

**Short answer: yes, NairaRail uses it — for autonomous payouts.**

| Payment | Who signs the USDC leg | Uses the program? |
|---|---|---|
| Normal payout (`NR_AGENT_MODE=payer`) | your wallet | no |
| Autonomous payout (`NR_AGENT_MODE=vault`) | the agent, via `execute_spl` | **yes** |

In vault mode the agent signs the spend; the program checks the owner-signed
rules — caps, allowlist, expiry, freeze, rolling 24-hour limit — and moves the
USDC **in the same instruction** that updates the spend counter. You can always
withdraw. No key can debit the vault.

It is live on devnet at
`7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8`
([Explorer](https://explorer.solana.com/address/7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8?cluster=devnet)),
with the mandate, vault, tracker and attestation accounts already provisioned.
Build and test it with:

```bash
make -C programs/mandate build
make -C programs/mandate suite
```

More: [`programs/mandate/README.md`](programs/mandate/README.md) and the frozen
[`INTERFACE.md`](programs/mandate/INTERFACE.md).

---

## Where things live

| Path | What it is |
|---|---|
| `backend/` | API, web app, Telegram bot, worker, chain adapter, receipts |
| `programs/mandate/` | the on-chain vault and rules program |
| `deploy/` | Docker, Caddy, compose, deploy helpers |
| `docs/` | product, pages, architecture, proof, deploy |
| `harness/`, `agents/`, `evidence/`, `state/` | the multi-agent build workspace (not runtime) |

---

## What is not built yet

- **Mainnet.** Real cNGN/USDC liquidity, a licensed desk, an audit.
- **Bank cash-out.** Turning cNGN into naira in a Nigerian bank account needs
  the issuer's merchant API and KYC.
- **Approval inbox.** Rules and caps work; the held-payout approval screen is
  not enabled.
- **Wallet display.** Token-2022 cNGN may not show in every third-party wallet.

---

## Docs

[Product](docs/PRODUCT.md) ·
[Pages](docs/PAGES.md) ·
[Architecture](docs/ARCHITECTURE.md) ·
[Proof](docs/PROOF.md) ·
[Deploy](docs/DEPLOY.md) ·
[Completeness](docs/COMPLETENESS.md)

---

Apache-2.0. See [`LICENSE`](LICENSE).

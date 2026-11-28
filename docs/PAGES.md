# NairaRail — pages and states

Every page the product needs, what it shows, what the user can do, and every
state that must exist. Mobile-first; desktop is the same layout with more room.

## 1. Sitemap

```
/                         landing
/app                      payer home            (tab)
/app/send                 single payout         (tab)
/app/send/quote           firm quote
/app/send/sign            wallet signature
/app/send/processing      settling
/app/send/done            receipt
/app/send/failed          failure
/app/activity             receipts              (tab)
/app/activity/<id>        one payout
/app/settings             settings              (tab)

/app/payees               saved people
/app/payees/new           add a person
/app/payday               batch payout
/app/payday/review        batch review
/app/payday/run           batch progress
/app/payday/done          batch summary
/app/rules                limits + autonomy
/app/rules/consent        sign the rule text

/r/<id>                   public receipt
/payouts/<id>             public statement
/claim/<id>               recipient claim (later)

/desk                     desk console (operator)
/metrics                  public metrics (optional)
```

Tabs: **Home · Send · Activity · Settings**. Everything else is a child screen
with a back parent.

## 2. Principles

1. **One primary action per screen.** The button names the outcome and the amount.
2. **A card for every money action.** Amount, rate, fee, min-out, expiry, sign.
3. **Every failure says what did not happen**: “No money moved.”
4. **Receipts are pages**, not toasts.
5. **Quote expiry is visible**, with a countdown and a refresh action.
6. **The recipient never needs an account** to verify a receipt.
7. **44 px targets, four tabs, one back parent.**

## 3. Landing — `/`

**Who:** anyone.
**Job:** explain the product in one screen and start a payout.

Content:

- headline: “Pay people in naira, from USDC, on Solana.”
- a live rate strip: 1 USDC = ₦X (desk quote, with timestamp).
- three claims: rate you can see · receipt they can verify · one signature.
- the proof line: 5 USDC → 7,000 cNGN, txid.
- primary CTA: **Start a payout** → `/app`.
- secondary: **See a receipt** → `/r/<id>`.
- footer: devnet/test funds badge, docs, status.

States: live rate, rate unavailable (show last known with timestamp), wrong
network (warn, do not start).

API: `GET /api/quote/public` → `{rate, source, at, expires_at}`.

## 4. Payer home — `/app`

**Who:** payer with a connected wallet.
**Job:** see the balance, the rate, who is due, and act.

Content:

- wallet + network pill; USDC balance; cNGN balance (if any).
- rate card: 1 USDC = ₦X, spread, freshness.
- **Pay** primary; **Payday** secondary.
- “Due this week” list: payees and amounts, if a schedule exists.
- recent receipts (3).
- alert strip: held payout, quote expired, desk offline, wrong network.

States:

- `loading` — skeleton balance and rate.
- `empty` — no payees: “Add your first person.”
- `no-wallet` — connect prompt.
- `wrong-network` — mainnet wallet on a devnet build; no action.
- `no-usdc` — balance 0; fund link.
- `offline` — RPC/desk unavailable; read-only, retry.
- `paused` — schedule paused; resume.
- `held` — a payout is waiting for approval.

API: `GET /api/me`, `GET /api/balances`, `GET /api/quote`, `GET /api/payouts?limit=3`.

## 5. Send — `/app/send`

A four-step flow; each step is a URL so back works.

### 5.1 Amount — `/app/send`

- toggle: **USDC** or **₦**.
- amount input, max button, fee line.
- saved payee chips; or **New person**.
- primary: **Continue**.
- states: empty amount, below minimum, above balance, above per-payout cap.

### 5.2 Payee — `/app/send?to=<id>`

- selected person: name, wallet, last payout.
- change / add new.
- if new: name + wallet address + optional memo; validate base58 and network.
- primary: **Get quote**.

### 5.3 Quote — `/app/send/quote`

The quote card:

| Field | Example |
|---|---|
| You send | 5.00 USDC |
| Rate | 1 USDC = ₦1,400 |
| Market reference | ₦1,428 (Jupiter) |
| Spread | 2.0% |
| Fee | included |
| They receive | ₦7,000.00 |
| Min received | ₦6,965.00 |
| Expires | 45 s countdown |
| Desk | `DxFV…` |

Actions: **Sign and pay** (primary), **Refresh quote**, **Cancel**.

States:

- `quote-live` — countdown.
- `quote-expired` — “Rate expired. No money moved.” Refresh.
- `quote-changed` — new rate outside tolerance; show the diff; refresh or cancel.
- `insufficient` — payer balance below amount.
- `desk-offline` — no quote; retry.
- `over-cap` — per-payout or weekly cap; explain which.
- `payee-not-allowed` — not on the allowlist.

API: `POST /api/quote` → `{quote_id, rate, amount_in, amount_out, min_out, fee, expires_at, desk}`.

### 5.4 Signing — `/app/send/sign`

- wallet prompt; the transaction is built and simulated first.
- states: `awaiting-wallet`, `rejected`, `simulation-failed`, `submitting`.

### 5.5 Processing — `/app/send/processing`

- spinner + “Settling both legs.”
- no fake progress; show the txid as soon as it exists.
- states: `confirming`, `slow` (after 30 s, show explorer link), `failed`.

### 5.6 Done — `/app/send/done?tx=<sig>`

- “₦7,000.00 sent to Ada.”
- receipt card: rate, both legs, txid, verify link.
- actions: **Send another**, **Share receipt**, **Done**.

### 5.7 Failed — `/app/send/failed`

- one sentence: “No money moved.”
- reason code and the human explanation.
- actions: retry (new quote), change amount, cancel.

## 6. Payday — `/app/payday`

**Who:** payer with saved payees.
**Job:** pay many people in one review.

### Pick — `/app/payday`

- list of payees with amount inputs; per-person currency toggle (USDC/₦).
- total, balance, cap check.
- “Add person”; “Select all”.
- primary: **Review N payouts**.

### Review — `/app/payday/review`

- one row per payee: amount, rate, amount out, min out.
- total out, total fee, rate reference.
- one approval per currency.
- primary: **Approve and pay**.
- states: held (rate moved), partial failure, insufficient, over cap.

### Run — `/app/payday/run`

- per-payee status: queued, signing, settled, failed, held.
- a failed leg does not stop the others; each has its own receipt.
- “A payout whose outcome is unknown is never retried on its own.”

### Done — `/app/payday/done?batch=<id>`

- summary: N paid, N held, N failed.
- link to the statement `/payouts/<id>`.
- per-payee receipts.

## 7. Payees — `/app/payees`

- list: name, wallet, currency, last paid, total paid.
- search; add; edit; archive.
- states: empty, loading, duplicate wallet, invalid address.
- **New person** — `/app/payees/new`: name, wallet, optional bank/recipient note, allowlist toggle.

## 8. Activity — `/app/activity`

- list of every payout: date, payee, amount, status, txid.
- filters: all, settled, held, failed.
- tap → `/app/activity/<id>` or `/r/<id>`.
- states: empty, loading, offline (cached list, read-only).

## 9. Receipt — `/r/<id>` (public)

**Who:** payer, recipient, anyone with the link.
**Job:** verify what happened without an account.

Content:

- amount in, rate, amount out, fee, spread.
- payer and recipient (truncated; full on expand).
- two legs: USDC transfer and cNGN transfer, each with mint, amount, txid.
- memo hash; “recompute” button that hashes the memo in the browser.
- status: verified / mismatch / not found.
- timestamp and slot.
- “This is a devnet receipt. Test funds.”

States: `verifying`, `verified`, `mismatch` (hash does not match), `not-found`,
`rpc-unavailable`.

API: `GET /api/receipts/<id>`; verification is client-side against the tx.

## 10. Statement — `/payouts/<id>` (public)

- batch summary: N payees, total in, total out, rate range.
- table of payees and amounts, each linking to its receipt.
- print/PDF button.
- names only in the link fragment if privacy is needed (later).

## 11. Rules — `/app/rules`

- per-payout cap, weekly cap, minimum rate, approval threshold, expiry.
- payee allowlist (select from saved payees).
- schedule: none / weekly / monthly, day and time.
- **Consent** — `/app/rules/consent`: the exact text to sign.
- states: no wallet, unsaved changes, signature rejected.
- actions: save (sign), pause, resume, revoke.

The consent text:

```
NairaRail: payout rules
Account: <payer>
Payees: <n> allowed
Per payout: 5 USDC
Per week: 20 USDC
Minimum rate: 1,390 NGN/USD
Ask me above: 10 USDC
Expires: 30 Nov 2026
Rule id: <id>
```

## 12. Settings — `/app/settings`

- wallet, network, disconnect.
- display currency (USDC / ₦).
- notifications (email, Telegram later).
- security: revoke agent, freeze, withdraw (mandate program).
- recovery.
- about: version, devnet badge, docs.

## 13. Claim — `/claim/<id>` (later)

For a recipient without a wallet:

- explains the amount and the token.
- “Create a wallet” or “Connect an existing wallet.”
- claims the cNGN transfer.
- receipt.

Not built; the first version assumes the recipient has a Solana wallet.

## 14. Desk console — `/desk` (operator)

- inventory: USDC and cNGN balances.
- live quotes: rate, spread, expiry, size limits.
- fills: time, payer, recipient, USDC in, cNGN out, status.
- P&L and inventory turns.
- circuit breaker: pause quoting.
- states: low inventory, stale price, paused.

## 15. Components

| Component | Used on | Contents |
|---|---|---|
| `WalletPill` | app | address, network, disconnect |
| `RateStrip` | landing, home | rate, source, freshness |
| `QuoteCard` | send, chat | amount, rate, spread, min-out, countdown, sign |
| `PayeeRow` | send, payday | avatar, name, wallet, amount |
| `CapBar` | home, send | spent / cap this week |
| `ReceiptCard` | done, activity, public | amounts, legs, txid, verify |
| `StatusPill` | everywhere | settled, held, failed, expired |
| `ConsentSheet` | rules | exact text, sign, cancel |
| `NoMoneyMoved` | every failure | the sentence and the reason code |

## 16. API surface

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/me` | wallet session, network |
| GET | `/api/balances` | USDC, cNGN |
| GET | `/api/quote` | public rate |
| POST | `/api/quote` | firm quote for a payout |
| POST | `/api/payouts` | create a single payout |
| POST | `/api/payouts/batch` | create a batch |
| GET | `/api/payouts` | list |
| GET | `/api/payouts/<id>` | one payout |
| GET | `/api/receipts/<id>` | receipt + tx |
| POST | `/api/payees` | add a payee |
| GET | `/api/payees` | list |
| POST | `/api/rules` | sign rules |
| POST | `/api/rules/pause` | pause |
| POST | `/api/rules/revoke` | revoke |
| GET | `/api/desk/state` | inventory, quotes |
| POST | `/api/desk/quote` | firm quote (desk) |
| POST | `/api/desk/fill` | co-sign a fill |

## 17. Data model

- `Payer` — wallet, network, display currency.
- `Payee` — name, wallet, currency, allowlisted, created_at.
- `Quote` — payer, payee, amount_in, rate, amount_out, min_out, fee, expires_at, desk.
- `Payout` — quote, status, txid, receipt_id, created_at.
- `Batch` — payouts, total, status.
- `Rule` — caps, allowlist, min_rate, threshold, expiry, version, signature.
- `Receipt` — payout, legs, memo_hash, slot, verified_at.
- `DeskFill` — payer, recipient, usdc, cngn, txid, status.
- `DeskInventory` — usdc, cngn, updated_at.

## 18. Current vs target

| Page | Today |
|---|---|
| `/` | old landing; rewrite |
| `/app` | old agent dashboard; rewrite |
| `/app/send` | not built |
| `/app/payday` | not built |
| `/app/payees` | not built |
| `/app/activity` | partial receipts |
| `/r/<id>` | not built |
| `/payouts/<id>` | not built |
| `/app/rules` | partial agent creation |
| `/desk` | not built |

The corridor logic, the fill script and the receipt hash exist. The pages above
are the product layer to build on top.

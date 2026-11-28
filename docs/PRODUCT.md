# NairaRail — product

Working name. The corridor is the product: **USDC in, naira out, on Solana, with a
receipt both sides can check.**

## 1. One line

> **Pay people in naira, from USDC, on Solana — at a rate you can see, with a
> receipt they can verify.**

## 2. The user

**The payer.** Holds USDC. Owes people in Nigeria every week or month: a remote
team, freelancers, family, a supplier.

Today they use a bank, a bureau de change, or a remittance app. They cannot see
the real rate, cannot split the fee, cannot prove what arrived, and cannot
schedule it without trusting an operator.

**The recipient.** Has a Solana wallet, or can create one. Wants naira, not a
dollar IOU and not a promise to pay later. Wants to check the amount without
asking the payer for a screenshot.

**The desk.** Provides naira liquidity and a firm quote. Earns the spread. Later
this is a market maker or an FX venue; on devnet it is a test desk.

## 3. The job

> **“Pay these people in naira this Friday. Tell me the rate, take it from my
> USDC, and give each of them a receipt.”**

The product is not “a wallet” and not “a dashboard.” It is this job, done in one
review.

## 4. The corridor

| Leg | Asset | Where | Today |
|---|---|---|---|
| Dollar | USDC `4zMM…ncDU` | Solana devnet | live (test funds) |
| Naira | cNGN `HfJW…5sg` | Solana devnet | live (issuer test token) |
| Venue | desk RFQ | devnet desk | live |
| Mainnet | USDC → cNGN via Orca/Jupiter | Solana mainnet | **coming soon** |
| Redemption | cNGN → Nigerian bank | issuer API | **coming soon** |

The devnet token is the issuer's test deployment, not a token we minted. That
matters: the custody and transfer code is the same code that will touch the
mainnet token. **cNGN is the Nigerian naira stablecoin issued by WrappedCBDC
Ltd, pegged 1:1 to the naira; see [cngn.co](https://www.cngn.co).**

## 5. The flow

### Single payout

1. Payer enters **amount** in USDC or naira.
2. Payer picks a **payee** (name + wallet).
3. Desk returns a **firm quote**: rate, spread, amount out, expiry.
4. Payer reviews: what leaves, what arrives, the rate, the fee.
5. Payer **signs once**.
6. One transaction:
   - payer USDC → desk
   - desk cNGN → recipient
   - receipt memo
7. Both sides get a **receipt page** with both legs and the hash.

### Payday

1. Payer selects a saved list.
2. One amount per person, or one total split.
3. Desk quotes each leg; the batch is held if the rate moves past the limit.
4. Payer reviews the whole list once.
5. One approval per currency.
6. Each payee gets their own fill and receipt.

### Schedule

“Every Friday, pay these people.” The agent prices the list on the day, holds it
if the rate is outside the payer's limit, and notifies the payer. The payer
confirms. A payout whose outcome is unknown is never retried blindly.

## 6. Rules the payer signs

- per-payout cap;
- weekly cap;
- payee allowlist;
- minimum rate (naira per dollar);
- approval threshold;
- expiry;
- freeze.

The rules are shown as **text**, and the payer signs the text. A changed rule is
a new version; old approvals do not carry over.

Today the native-SOL vault enforces these on-chain. USDC enforcement needs the
SPL vault (next program change); until then the desk and the app enforce them,
and the program fails closed on non-native mints.

## 7. Surfaces

| Surface | Who | Job |
|---|---|---|
| **Payer app** `/app` | payer | home, send, payday, payees, activity, rules, settings |
| **Public receipt** `/r/<id>` | both | recompute and verify one payout |
| **Statement** `/payouts/<id>` | payer | shareable proof of a batch |
| **Desk** `/desk` | operator | inventory, quotes, fills, spread, P&L |
| **Telegram** | payer | quote, confirm, alerts (later) |
| **Metrics** `/metrics` | public | volume, fills, failures (optional) |

The page-by-page contract is in [`PAGES.md`](PAGES.md).

## 8. Pricing

- **Desk spread** on the FX leg (the proof used 1,400 vs a ~1,428 market rate).
- Later: a flat fee per payout, or a subscription for scheduled paydays.
- No hidden fee inside the rate; the quote shows the market reference and the
  spread.

## 9. Trust model

| Question | Answer |
|---|---|
| Who holds the payer's USDC before the payout? | The payer's wallet |
| When does it move? | In the same transaction as the cNGN leg |
| Can the desk take the USDC and not pay? | Not in a settled fill: both legs are in one transaction |
| Can the issuer freeze the naira? | **Yes** — freeze authority and permanent delegate |
| Can the platform move funds? | No; it quotes and relays |
| What if the desk is down? | No fill; the payer keeps the USDC |
| What if the app is down? | The receipt and the tokens are on-chain |
| Is the guard audited? | **No** |

## 10. What is real vs coming soon

**Real on devnet**

- issuer cNGN token, faucet, Token-2022 custody;
- wallet-to-wallet cNGN transfer;
- atomic USDC → cNGN fill with two signers;
- receipt memo inside the fill;
- the mandate program (guard): native SOL and SPL vault, 82 native + 36 SPL
  assertions on a local validator;
- vault mode: autonomous payout with the payer absent;
- payer web app with SIWS, receipt page, payday batch and schedules;
- Telegram bot and the conversational agent;
- mainnet route quote (read-only).

**Coming soon**

- mainnet corridor and real liquidity;
- cNGN redemption to a Nigerian bank (issuer API + KYC);
- approval inbox for held payouts;
- Token-2022 rendering in third-party wallets;
- audit.

## 11. Business and regulation

Cross-border payout is regulated. A mainnet launch needs one of:

- a licensed partner (the issuer or a remittance company) as the operator;
- a jurisdiction where the activity is permitted;
- a pure software model where the payer and desk settle peer-to-peer.

The product can start as software for crypto-native teams paying Nigerian
contractors, where the recipient cashes out through their own exchange. That is
a real use case before any licence.

## 12. Metrics

- quote-to-fill rate;
- median time from review to settled;
- spread vs market;
- failed or held payouts;
- repeat payers;
- payout volume and recipients paid;
- desk inventory turns.

## 13. Roadmap

1. **Mainnet pilot** with a licensed desk partner.
2. **Redemption** to bank accounts through the issuer.
3. **Approval inbox** for held payouts.
4. **Audit** of the mandate program.
5. **Second corridor** only after the first is profitable.

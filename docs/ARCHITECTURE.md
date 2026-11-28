# NairaRail — architecture

The system has five moving parts: the payer's wallet, the payer app, the desk,
the cNGN token, and the receipt. The guard is a sixth part, implemented in
[`programs/mandate`](../programs/mandate/README.md): it lets an agent spend from
an owner-signed vault without the payer signing every time.

## 1. Components

```
┌──────────────────┐        ┌──────────────────┐
│  Payer app /app  │───────►│  Quote + payout  │
│  wallet connect  │        │  API (server)    │
└────────┬─────────┘        └────────┬─────────┘
         │ sign                      │ quote
         ▼                           ▼
┌──────────────────┐        ┌──────────────────┐
│  Payer wallet    │        │  Desk (RFQ)      │
│  USDC            │        │  cNGN inventory  │
└────────┬─────────┘        └────────┬─────────┘
         │                           │
         └───────────┬───────────────┘
                     ▼
          one atomic Solana transaction
          ┌───────────────────────────┐
          │ USDC  payer → desk        │
          │ cNGN  desk  → recipient   │
          │ memo  receipt hash        │
          └─────────────┬─────────────┘
                        ▼
          ┌───────────────────────────┐
          │ Recipient wallet (cNGN)   │
          │ Public receipt /r/<id>    │
          └───────────────────────────┘
```

## 2. A payout, step by step

1. **Payer** connects a Solana wallet and enters an amount and a payee.
2. **App** asks the desk for a firm quote: rate, spread, amount out, min out,
   expiry.
3. **App** simulates the transaction: both token accounts exist or can be
   created, the payer has the USDC, the desk has the cNGN, the recipient's
   account is valid.
4. **Payer** signs.
5. **Desk** co-signs the same transaction.
6. **Solana** executes both legs atomically. If one fails, neither lands.
7. **App** reads the confirmed transaction and builds the receipt.
8. **Both sides** open `/r/<id>`, which recomputes the memo hash and checks the
   two transfers against the transaction.

There is no point at which the desk holds the payer's USDC without the cNGN leg
in the same transaction.

## 3. The desk

The desk is the stand-in for an FX venue.

- Holds cNGN inventory and USDC.
- Publishes a firm quote with an expiry and a maximum size.
- Co-signs the cNGN leg.
- Never signs the payer's USDC leg.
- Can refuse to quote (low inventory, stale price, circuit breaker).

On mainnet the desk becomes a market maker or a venue adapter. The API shape
stays the same: **quote → fill**.

## 4. The tokens

| Asset | Cluster | Mint | Standard |
|---|---|---|---|
| USDC | devnet | `4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU` | classic SPL |
| cNGN | devnet | `HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg` | Token-2022 |
| USDC | mainnet | `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` | classic SPL |
| cNGN | mainnet | `3jiqwBQVRC5zRwHyqvnkQurebJ5RNxg3F5fXMwaxgkv8` | Token-2022 |

The cNGN mint has a freeze authority and a permanent delegate held by the
issuer. That is a deliberate issuer control, not a bug in the product. The UI
must say so.

## 5. Receipts

A receipt is not a database row. It is:

- the two transfers in a confirmed transaction;
- a memo containing the quote, amounts, rate, nonce and timestamp;
- a SHA-256 of that memo;
- a public page that recomputes the hash and reads the transaction.

If the app disappears, the receipt still verifies from the chain and the memo.

## 6. The guard (`programs/mandate`)

The guard is the on-chain Solana program at
[`programs/mandate`](../programs/mandate/README.md). It holds a vault and
enforces an owner-signed mandate: caps, allowlists, approval thresholds, expiry,
freeze and a rolling spend counter.

It supports both a native SOL vault and an **SPL vault**:

- a token account owned by the vault PDA, one per mint;
- `deposit_spl`: permissionless funding of the vault;
- `execute_spl`: the agent requests a transfer; the program checks the policy
  and signs the SPL transfer with the vault PDA **in the same instruction** that
  writes the spend counter;
- `withdraw_spl`: owner exits at any time;
- the same per-mint spend tracker as the native path.

The SPL path is implemented and tested (82 native + 36 SPL assertions on a local
validator) and is used by **vault mode** (`NR_AGENT_MODE=vault`), where the agent
signs and the payer does not. In the default payer-signed mode the program is
not involved: the payer signs the USDC leg and the app enforces the rules.

## 7. Environments

| Environment | Assets | Desk | Status |
|---|---|---|---|
| local validator | test SPL mint | local keys | for program tests |
| devnet | Circle USDC, cNGN testnet | devnet desk | **current** |
| mainnet | real USDC, real cNGN | market maker / venue | **coming soon** |

The code reads the cluster from configuration. No mainnet path is enabled in this
build.

## 8. Failure modes

| Failure | Behaviour |
|---|---|
| Desk offline | no quote; payer keeps USDC |
| Rate moves past limit | quote expires; re-quote or hold |
| Payer has no USDC | block before signing |
| Desk has no cNGN | refuse to quote |
| Recipient has no token account | create it in the same transaction |
| One leg fails | whole transaction fails; no partial payout |
| RPC down | read-only cached view; no signing |
| App down | receipt and tokens remain on-chain |
| Issuer freezes cNGN | transfer fails; surface the issuer reason |

## 9. Security notes

- The desk key is a co-signer, not a custodian. It cannot move the payer's USDC
  alone.
- The app never holds a private key.
- Every transaction is simulated before the wallet prompt.
- No blind retries: a payout whose outcome is unknown is marked unknown.
- Test funds are labelled everywhere.
- The guard program is unaudited; do not put real money in it.

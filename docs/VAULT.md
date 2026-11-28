# The NairaRail vault

The vault is the part of NairaRail that lets the agent pay **without asking for a wallet signature on every payout**. It is a USDC account owned by the NairaRail guard program, not by a person and not by the bot.

You fund it once, sign the rules once, and the agent can then pay inside those rules. The wallet still owns the vault: only the owner can change the rules or withdraw.

## What it is

A **program-owned USDC vault** with an **owner-signed mandate**.

- The USDC sits in a token account whose authority is a program PDA, not a hot wallet.
- The owner signs a mandate: which mints, which destinations, per-payout cap, rolling-window cap, minimum rate, approval threshold, expiry, freeze.
- A separate **agent key** can call `execute_spl` to pay an allowlisted destination, inside those limits.
- The agent key **cannot withdraw**, cannot add a destination, cannot change a cap and cannot move the vault to another mint.
- Every spend updates an on-chain spend tracker in the same instruction. The receipt memo records the payout.

## What it is used for

Use the vault when you want the agent to pay **without you present**:

- a scheduled payday or recurring transfer;
- a payout triggered from Telegram with `/auto`;
- an agent decision inside a budget you already approved;
- a payout where the recipient should not wait for you to open a wallet.

Use the normal **wallet-signed payout** when you want to approve that one payment yourself. Both paths end in the same atomic USDC → cNGN transaction and the same public receipt.

| Path | Who signs the USDC leg | Best for |
| --- | --- | --- |
| Wallet payout (`/pay`, web Send) | your wallet, every time | one-off payments you want to see and approve |
| Vault payout (`/auto`, web Vault card) | the agent, inside the mandate | scheduled, recurring or agent-initiated payouts |

## What it is not

- It is **not a general wallet**. Do not keep your whole balance there.
- It is **not a bank account**. There is no deposit insurance and no fiat redemption in this build.
- It is **not unlimited authority**. The agent is bounded by the mandate and the on-chain guard; a compromised agent key still cannot exceed the caps or pay outside the allowlist.
- It is **not a replacement for the owner**. The owner can freeze the mandate, withdraw, rotate the agent and change the rules.

## How to use it

### Web

Open **Agent → Mandate vault**. The card shows the configured vault, the owner and the vault token. Choose a saved payee, enter an amount, review, then confirm. The agent checks the policy and pays from the vault.

### Telegram

```
/vault
```

shows the configured vault and its owner. Then:

```
/auto 0.10 Ada
```

builds a review card. Tap **Run vault payout** to confirm. The bot pays from the vault and posts the transaction and receipt back in the chat. The bot never sees a private key.

### API

- `GET /v1/vault` — configured vault, owner, vault token, cluster.
- `POST /v1/vault/pay` — one policy-checked vault payout: `{ "payee_id": "...", "amount_usdc": 100000 }`.

## Limits and safety

- **Per payout** and **rolling window** caps are checked on-chain.
- **Destination allowlist**: the agent can only pay wallets the owner added.
- **Minimum rate**: no fill below the owner's floor.
- **Approval threshold**: above it, the owner must co-sign.
- **Expiry and freeze**: the mandate can expire or be frozen without touching the agent.
- **One action per run** in the autonomous agent; an unknown send outcome is never retried automatically.
- **The on-chain guard is final.** The app and the agent are pre-checks; the program is the authority.
- **Receipts are public.** The receipt page recomputes the memo hash and reads both transfers from the chain.

## Current devnet deployment

Each payer creates their own vault from the web app at `/vault-setup`. The owner wallet signs the mandate once and deposits USDC; the agent key is authorised on that mandate. The program derives the mandate, vault, tracker and attestation accounts from the owner and the agent, so every payer has a separate vault. The owner can freeze it, withdraw, rotate the agent and change the caps. Mainnet and bank redemption are not part of this build.

Program: `7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8`

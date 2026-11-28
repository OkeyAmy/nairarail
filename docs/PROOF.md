# Proof — devnet

Two real transactions. Test funds only.

## 1. Payer-signed payout

0.1 USDC → **139.990880 cNGN** at the live Jupiter rate minus the 200 bps desk
spread. One transaction, both legs and the receipt memo.

| | |
|---|---|
| Transaction | [`3NqekXVyHZRwbYQ18dFAh756Lv95UKm2zGJjhPxtQBDeGS4J4mLAWdGkzsRHch7dN3YK9SeFLM4458gnN7WQZHhb`](https://explorer.solana.com/tx/3NqekXVyHZRwbYQ18dFAh756Lv95UKm2zGJjhPxtQBDeGS4J4mLAWdGkzsRHch7dN3YK9SeFLM4458gnN7WQZHhb?cluster=devnet) |
| Payer | `2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3` |
| Desk | `DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u` |
| Recipient | `8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv` |
| Rate | 1,428,478,368 micro → 1,399,908,800 micro after spread |
| Legs | 0.1 USDC payer → desk; 139.990880 cNGN desk → recipient |
| Memo | inside the same transaction |

## 2. Autonomous payout — payer absent

The agent signed `execute_spl`; the desk co-signed the naira leg. The mandate
vault spent 0.1 USDC and the recipient received 140 cNGN.

| | |
|---|---|
| Transaction | [`3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y`](https://explorer.solana.com/tx/3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y?cluster=devnet) |
| Mandate | `3yPe3MWdbwCqAYVMhib7H5Kc54G5jyq5th7Z4wVZoNZy` |
| Agent | `H26vhtKFFhHrg4azsQtAzZ9NGi7h9cRaGRkpQ2RVkWLS` |
| Signers | agent + desk; payer not a signer |
| Legs | 0.1 USDC vault → desk; 140 cNGN desk → recipient |
| Memo | `mode:"vault"` inside the same transaction |

## Layers

| Layer | Result |
|---|---|
| cNGN devnet mint `HfJW…5sg` (Token-2022, 6 dp) | PASS |
| cNGN faucet, 5,000 per address / 24 h | PASS |
| Token-2022 ATA creation + transfer | PASS |
| Atomic USDC → cNGN fill | PASS |
| Receipt memo + SHA-256 | PASS |
| SPL vault `deposit_spl` / `execute_spl` / `withdraw_spl` | PASS |
| Guard caps, allowlist, freeze, expiry | PASS (82 native + 36 SPL) |
| Mainnet USDC → cNGN route | quoted read-only |

## Tokens

| Asset | Cluster | Mint |
|---|---|---|
| USDC | devnet | `4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU` |
| cNGN | devnet | `HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg` |
| cNGN | mainnet | `3jiqwBQVRC5zRwHyqvnkQurebJ5RNxg3F5fXMwaxgkv8` |

## Not proven

- Mainnet settlement, audit and licensed liquidity.
- cNGN redemption to a Nigerian bank account (issuer API + KYC).
- Hardware TEE or attestation.
- Token-2022 display in third-party wallets.

## Verify a receipt

The receipt page recomputes the memo SHA-256 in the browser and reads both
transfers from the confirmed transaction:

```
/r/<receipt_id>
```

The live deployment is `https://nairarail.okeyamy.xyz` when deployed.

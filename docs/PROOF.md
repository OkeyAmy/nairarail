# Proof — devnet

Two real devnet transactions, test funds only.

## Payer-signed fill

```
txid    3NqekXVyHZRwbYQ18dFAh756Lv95UKm2zGJjhPxtQBDeGS4J4mLAWdGkzsRHch7dN3YK9SeFLM4458gnN7WQZHhb
0.1 USDC → 139.990880 cNGN
rate    1,428,478,368 → 1,399,908,800 (200 bps)
memo    in the same transaction
```

## Autonomous vault fill — payer absent

```
txid    3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y
agent + desk signed
vault   0.1 USDC → desk
desk    140 cNGN → recipient
```

## Layers

| Layer | Result |
|---|---|
| cNGN devnet mint `HfJW…5sg` (Token-2022) | PASS |
| Faucet 5,000 / address / 24h | PASS |
| Token-2022 ATA + transfer | PASS |
| Atomic USDC → cNGN fill | PASS |
| Receipt memo + SHA-256 | PASS |
| SPL vault `deposit_spl` / `execute_spl` / `withdraw_spl` | PASS |
| Guard caps, allowlist, freeze, expiry | PASS (82 native + 36 SPL) |
| Mainnet USDC → cNGN route | quoted read-only |

## Not proven

- Mainnet settlement.
- cNGN redemption to a Nigerian bank (issuer API + KYC).
- Hardware TEE or attestation.
- Mainnet audit.

## Tokens

| Asset | Cluster | Mint |
|---|---|---|
| USDC | devnet | `4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU` |
| cNGN | devnet | `HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg` |
| cNGN | mainnet | `3jiqwBQVRC5zRwHyqvnkQurebJ5RNxg3F5fXMwaxgkv8` |

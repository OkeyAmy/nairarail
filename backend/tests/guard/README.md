# Guard layer — SPL vault (B4)

Owner: B4. Code lives in `programs/mandate/`; this directory holds the guard
layer's tests and run notes. Contract: `backend/INTERFACE.md` §8 and
`programs/mandate/INTERFACE.md` §3.2 / §4.3 / §11.

## What the guard now does

The mandate program (tags 23/24/25) can hold and spend an SPL mint under the same
owner-signed policy as native SOL:

| Instruction | Signer | Purpose |
|---|---|---|
| `deposit_spl` (23) | any funder | create `Vault` + `VaultToken` PDAs on first use; `TransferChecked` into the vault |
| `execute_spl` (24) | agent (+owner over threshold) | policy checks, then `TransferChecked` out, signed by the `Vault` PDA |
| `withdraw_spl` (25) | owner | unconditional exit, signed by the `Vault` PDA |

- Vault token account: `[b"vault-token", mandate, mint]`, authority = `Vault` PDA
  `[b"vault", mandate, mint]`. No key controls either.
- Same tracker: per-tx max, rolling 24 h cap, cooldown, hourly rate, UTC hours,
  approval threshold. The tracker is mint-keyed, so SOL and each token mint have
  independent counters.
- Destination allowlist is checked on the **owner** of the destination token
  account; the instruction requires the declared destination wallet to be that
  owner.
- Token programs are a closed set (SPL Token and Token-2022); the native mint is
  rejected on the SPL path (`UnsupportedMint`).

## Tests

### Offline ABI (fast, no validator)

```bash
node --test backend/tests/guard/*.test.mjs
```

Pins instruction tags, field order, account order/flags, PDA derivation, token
account/mint decoding, and the error codes the backend maps.

`@solana/web3.js` resolves from `programs/mandate/client/node_modules`.

### Local validator — SPL end-to-end (no devnet)

```bash
# 1. build the program
cargo build-sbf --manifest-path programs/mandate/Cargo.toml

# 2. boot a validator with it preloaded (ports chosen to avoid collisions)
solana-test-validator --reset --quiet --ledger /tmp/mandate-spl-ledger \
  --rpc-port 18999 --gossip-port 18900 --faucet-port 18997 \
  --faucet-per-request-sol-cap 1000 --faucet-per-time-sol-cap 100000 \
  --dynamic-port-range 18910-18960 \
  --bpf-program 7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8 \
    programs/mandate/target/deploy/mandate.so

# 3. run the suite (36 assertions)
node programs/mandate/tests/spl/run-spl-tests.mjs --url http://127.0.0.1:18999
```

Note: `solana-test-validator --rpc-port N` also binds the RPC websocket on `N+1`;
keep that port free.

Covered: mint/ATA setup, first-deposit PDA creation, deposit mint/program pins,
execute at per-tx max, per-tx+1 DENY, destination allowlist DENY, destination
mint mismatch DENY, agent mismatch DENY, replay DENY, rolling cap equality ALLOW
and cap+1 DENY, approval threshold (missing signature DENY, co-signed passes the
gate), freeze DENY, stranger withdraw DENY, owner withdraw while frozen ALLOW,
and the same flow over a Token-2022 mint (the cNGN/USDC class).

### Native regression

```bash
make -C programs/mandate suite
```

The 82 native assertions plus the 15-step e2e must stay green; the SPL work only
added dispatch arms and shared helpers, no existing instruction changed.

## Not in scope

- No devnet deploy (upgrade buffer ≈ 0.63 SOL).
- No mainnet.
- Value-moving routes/swaps and Token-2022 transfer-fee accounting are deferred
  (`programs/mandate/INTERFACE.md` §9).

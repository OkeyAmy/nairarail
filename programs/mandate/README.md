# `programs/mandate` — Sealed Mandate on-chain custody program (P2)

A Solana program that holds a vault and enforces an owner-signed mandate before
any money moves. It is the **authoritative value layer** of the hybrid model
(board decision #17): the TEE decides *meaning*, the chain decides *value*.

> No key can move the vault. Every outflow is an instruction that re-checks the
> owner-signed policy and updates the rolling spend counter in the same
> instruction that moves the lamports.

- **Interface (frozen):** [`INTERFACE.md`](INTERFACE.md) — account layouts,
  instruction ABI, error codes, PDAs, invariants, deviations, audit list.
- **IDL:** [`idl/mandate.json`](idl/mandate.json)
- **Client + tests:** [`client/`](client) (Node, `@solana/web3.js` v1)
- **Program id (devnet/local):** `7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8`
- **Cluster:** devnet / local validator only. **No mainnet** (decision #23/#29).

## What is implemented

| Account | Purpose |
|---|---|
| `Mandate` | owner, agent signer, policy, code-hash pin, status, expiry, guardians, attestation policy; monotonic `version` |
| `Vault` | program-owned lamport vault; no key can debit it, only `execute`/`withdraw` |
| `SpendTracker` | 24 hourly buckets × 8 mint slots + monotonic `intent_seq`; updated atomically with the transfer |
| `LogAnchor` | 168-entry ring of hourly Merkle roots (7 days) |
| `AttestationRecord` | registrar-signed `(code_hash, quote_sha256, expiry)` freshness record |

Instructions: `initialize`, `deposit`, `execute`, `withdraw`, `freeze`,
`update_policy`, `set_guardians`, `log_anchor`, granular policy setters
(`set_limits`, `add/remove_destination`, `add/remove_program`, `set/remove_route`,
`set_window`, `set_attestation`), owner rotation (`propose_owner`,
`accept_owner`, `guardian_rotate_owner`, `cancel_owner_proposal`), `attest`, and
a reserved `migrate` hook that fails closed.

`execute` checks, in order: agent identity → status → expiry → freeze →
policy version → mint allowlist → per-tx max → owner/approval threshold →
destination allowlist → attestation freshness + code-hash pin → route allowlist
→ rent floor → intent sequence → cooldown/rate/hours → rolling 24 h cap. Only
then does it move lamports, and the counter write is in the same instruction.

## Build

The toolchain is free: Agave CLI (installed by `release.anza.xyz/stable/install`),
`cargo-build-sbf`, Node. No Anchor, no paid RPC.

```bash
make -C programs/mandate build        # -> target/deploy/mandate.so (~123 KB)
make -C programs/mandate build-mock   # test fixture for allowlisted CPI
make -C programs/mandate check        # host cargo check + layout unit test
```

## Test (local validator, free)

```bash
make -C programs/mandate suite
```

This boots `solana-test-validator` on port 18899 with both programs preloaded
(gossip 18800, faucet 18897, dynamic 18910-18960), then runs:

- `client/run-tests.mjs` — **82 assertions / real transactions**: exactly-at-cap
  ALLOW, cap+1 DENY, per-tx max, destination and program allowlists, metas-hash
  tamper, replay, approval threshold, freeze/unfreeze asymmetry, 2-of-3 guardian
  threshold, second-wallet rejection (c10), agent-cannot-withdraw, log-root
  tamper/rewind, attestation mismatch/expiry, SAS fail-closed, expiry, owner
  rotation timelock, reserved migrate.
- `client/e2e-local.mjs` — the six-step script-driven run with signatures:
  initialize → deposit → execute → block over-cap → freeze → withdraw.

Evidence: `evidence/A2/00-program-show.txt`, `02-local-tests.txt`,
`03-e2e-local.txt`, `local-tests.json`, `e2e-local.json`.

## Deploy to devnet (free)

```bash
solana-keygen new -o ~/.config/solana/dev3hack/devnet-owner.json   # once
solana airdrop 2 -k ~/.config/solana/dev3hack/devnet-owner.json --url devnet
make -C programs/mandate build
bash programs/mandate/scripts/deploy-devnet.sh
node programs/mandate/client/e2e-devnet.mjs        # same flow + explorer links
```

The program keypair lives **outside the repo** at
`~/.config/solana/dev3hack/mandate-program.json`; only its public address is
committed. Any keypair can redeploy locally at a different address because the
program always uses the runtime `program_id` for ownership and PDAs.

If the devnet faucet is rate-limited, the e2e script exits 3 with the exact
blocker and spends nothing (zero-spend constraint, decision #30).

## Audit notes

The custody-critical code is small and deliberately boring:

- `src/util.rs::move_lamports` — the only place lamports are mutated. Checked
  math, rent floor, no self-transfer, writability checks.
- `src/processor.rs::execute` — linear check list; every branch has a code.
- `src/processor.rs::check_attestation` — pin + freshness, fail-closed; a stale
  or mismatched record blocks spending, never withdrawal.
- `src/processor.rs::log_anchor` — append-only ring, program-controlled cursor.
- `src/util.rs::cast_mut/cast_ref` — discriminator + exact length + alignment;
  bytemuck errors become program errors, never panics.
- No `unwrap`/`expect`/`panic!` on a value path. `checked_*` for every sum.

Known bounded behaviours, stated rather than hidden:

- A CPI route may **not** include the vault/mandate/tracker, so an allowlisted
  program cannot move value in P2 (swap routes are P3).
- An allowlisted program could re-enter `execute` (the agent is an outer
  signer). Re-entry is bounded by the same policy and sees the already-updated
  counter, so it cannot exceed the cap; it can consume the window.
- `intent_seq` must strictly increase, so a stolen agent key can jump it to
  `u64::MAX` and brick the agent's future actions (funds are still
  owner-withdrawable). Owner-side seq reset is a P3 consideration.
- Native SOL only in P2; non-native mints fail closed with `UnsupportedMint`.

## Deviations from `reports/system-design.md` §6.1

See `INTERFACE.md` §8. In short: policy writes are split (Solana's 1232-byte
tx limit), buckets are `u64`, `intent_seq` lives only in the tracker, the vault
is native-SOL only in P2, the SAS adapter is reserved (registrar record now,
same gate), routes are call-only, and the log ring is 168 × 56 bytes (under the
10 KB CPI-growth limit) with the anchor tx supplying slot/timestamp.

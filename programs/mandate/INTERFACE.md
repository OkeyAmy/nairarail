# Mandate program — frozen interface (P2)

**Status: FROZEN for A3/A4 as of epoch 30, P2.** Every byte, account index and
error code below is the contract. Changes require a board decision and a bump of
`INTERFACE_VERSION`.

**B4 SPL extension (P3, additive).** Tags 23/24/25 add SPL/Token-2022 custody.
No existing instruction, account layout, error code or event changed; the new
surface is documented in §3.2, §4.3 and §11. The `Vault`/`SpendTracker` accounts
are reused unchanged (they were already mint-keyed).

| | |
|---|---|
| Program id (devnet + local) | `7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8` |
| Program name | `mandate` |
| Cluster | devnet first; local validator for tests. **No mainnet** until audit + approval (decision #23/#29). |
| Model | Hand-written `solana-program` 6.x, no Anchor. Fixed-size zero-copy accounts, tag+fields instruction ABI. |
| Client | `client/lib.mjs` (JS) — encoders, PDA helpers, decoders, send/expect-fail |
| IDL | `idl/mandate.json` (machine-readable mirror of this document) |
| Mock CPI program (tests only) | `3zgF5ThYJG3TaKdMSdDxPW3PEVFbApbRkVMVKbJ7oR2v` |
| Deploy keypair | `~/.config/solana/dev3hack/mandate-program.json` (never committed) |

The program is the **authoritative value layer** of the hybrid model
(decision #17): the TEE decides *meaning*, the chain decides *value*. The single
sentence the program exists to make true:

> No key can move the vault. Every outflow is an instruction that re-checks the
> owner-signed policy and updates the rolling spend counter **in the same
> instruction that moves the lamports**.

---

## 1. PDAs

All seeds are byte strings; `agent` is the TEE-generated Ed25519 pubkey.

| Account | Seeds | Space (bytes) |
|---|---|---|
| `Mandate` | `["mandate", owner(32), agent(32)]` | 3184 |
| `Vault` (per mint) | `["vault", mandate(32), mint(32)]` | 112 |
| `VaultToken` (per mint) | `["vault-token", mandate(32), mint(32)]` | 165 (token account) |
| `SpendTracker` | `["spend", mandate(32)]` | 3464 |
| `LogAnchor` | `["log", mandate(32)]` | 9464 |
| `AttestationRecord` | `["attestation", mandate(32)]` | 168 |

`NATIVE_MINT = So11111111111111111111111111111111111111112` is used as the
ledger namespace for lamports (not wrapped SOL; the Vault holds lamports).
The native-SOL `Vault` is created by `initialize` with
`mint = NATIVE_MINT`. For an SPL mint the same `Vault` layout is used with
`mint = <token mint>` and is created lazily by the first `deposit_spl`.
The `VaultToken` account is a plain SPL token account (owned by the SPL Token or
Token-2022 program) whose **authority is the `Vault` PDA**. It is created by the
first `deposit_spl`; no key controls it.
The **agent PDA** referenced by the SAS decision (#22) is the `Mandate` PDA.

A second mandate for the same owner requires a different agent key: the pair
`(owner, agent)` is the identity. Owner rotation keeps the address (§4.17/18).

---

## 2. Account layouts (byte-exact, little-endian)

Every account starts with an 8-byte discriminator derived as
`sha256("account:<Name>")[..8]`, then a `#[repr(C)]` struct with no padding
(all fields are `Pod`; the build asserts every size).

```
Mandate disc = 71 d8 62 9f b9 3f 37 12   (3184 bytes)
 0    8   discriminator
 8    8   version: u64            monotonic policy version (starts at 1)
16   32   owner: [u8;32]          the only authority for mutations
48   32   agent_signer: [u8;32]   TEE key; can only execute
80   32   pending_owner: [u8;32]  zero = none
112   8   owner_rotate_after: i64
120  32   code_hash: [u8;32]      owner-pinned compose hash (Q14)
152  32   policy_hash: [u8;32]    hash of the human-readable mandate doc
184   8   created_at: i64
192   8   expires_at: i64         hard stop, no one needs to be online
200   1   status: u8              0 Active, 1 Frozen, 2 Closed
201   1   bump: u8
202   1   guardian_threshold: u8
203   1   flags: u8               reserved (0)
204   4   _pad0
208 2832  policy: Policy
3040  96  guardians: [[u8;32];3]
3136  48  attestation: AttestationPolicy

Policy (2832 bytes, inside Mandate at 208)
  0  512  mints: [MintLimit;8]            (64 each)
512 1280  destinations: [Destination;32]  (40 each)
1792 448  programs: [ProgramRule;8]       (56 each)
2240 576  routes: [RouteTemplate;8]       (72 each)
2816   4  cooldown_secs: u32              0 = off
2820   2  max_actions_per_hour: u16      0 = off
2822   1  hours_start: u8                UTC hour; 0/0 = no window
2823   1  hours_end: u8
2824   1  reduce_only_on_freeze: u8      0/1
2825   3  _pad
2828   4  _tail

MintLimit (64)        mint[32] | per_tx_max u64 | window_cap u64 |
                      approval_threshold u64 | used u8 | pad[7]
Destination (40)      key[32] | used u8 | pad[7]
ProgramRule (56)      program_id[32] | discriminator[8] | max_outflow u64 |
                      used u8 | pad[7]
RouteTemplate (72)    metas_hash[32] | program_id[32] | route_id u16 |
                      max_slippage_bps u16 | used u8 | pad[3]
AttestationPolicy(48) mode u8 (1 registrar, 2 SAS reserved) | pad[7] |
                      registrar[32] | max_age_secs i64
```

```
Vault disc = d3 08 e8 2b 02 98 75 77   (112 bytes)
 0   8 disc | 8 32 mandate | 40 32 mint | 72 u64 total_deposited |
80 u64 total_withdrawn | 88 u64 total_spent | 96 u64 rent_exempt_min |
104 u8 bump | 105 pad[7]
```

```
SpendTracker disc = b4 11 c3 b4 a2 cf ef cd   (3464 bytes)
 0   8 disc | 8 32 mandate | 40 u64 intent_seq | 48 i64 last_action_ts |
56 i64 window_hour_ts | 64 u16 actions_this_hour | 66 u8 bump | 67 pad[5] |
72 [MintSpend;8] (424 each)

MintSpend (424)   mint[32] | buckets: [Bucket;24] (384) | used u8 | pad[7]
Bucket (16)       start: i64 (hour floor, unix secs) | amount: u64
```

```
LogAnchor disc = 0a c6 c5 21 79 28 8c fd   (9464 bytes = 168 hourly roots)
 0   8 disc | 8 32 mandate | 40 u64 total | 48 u16 next_index | 50 u8 bump |
51 pad[5] | 56 [LogEntry;168] (56 each)

LogEntry (56)  root[32] | event_count u64 | first_seq u64 | last_seq u64

`slot` and `ts` of an anchor are not stored: they are on the transaction that
wrote the root, and dropping them keeps the account at 9,456 bytes, under
Solana's 10,240-byte per-account growth limit for an account created inside a
CPI. See Deviations #11.
```

```
AttestationRecord disc = 21 89 0d c1 27 e8 d8 3f   (168 bytes)
 0  8 disc | 8 32 mandate | 40 32 registrar | 72 32 code_hash |
104 32 quote_sha256 | 136 i64 issued_at | 144 i64 expires_at |
152 u64 seq | 160 u8 bump | 161 pad[7]
```

---

## 3. Instruction ABI

`data[0]` is the tag. All integers little-endian. **Trailing bytes are
rejected** (`InvalidInstruction`): there is no lenient decoding and no hidden
field.

| tag | instruction | signer | args (in order after tag) |
|---|---|---|---|
| 0 | `initialize` | owner | agent[32], code_hash[32], policy_hash[32], expires_at i64, attest_max_age_secs i64 |
| 1 | `deposit` | any funder | mint[32], amount u64 |
| 2 | `execute` | agent (+owner iff over threshold) | mint[32], amount u64, intent_seq u64, policy_version u64, kind u8, route_id u16, cpi_len u8, cpi_data[cpi_len ≤ 24] |
| 3 | `withdraw` | owner | amount u64 |
| 4 | `freeze` | owner, or one guardian to freeze | frozen u8 (1 freeze, 0 unfreeze) |
| 5 | `update_policy` | owner | expected_version u64, code_hash[32], policy_hash[32], expires_at i64, reduce_only_on_freeze u8 |
| 6 | `set_guardians` | owner | expected_version u64, guardian[3][32], threshold u8 |
| 7 | `log_anchor` | agent or owner | root[32], event_count u64, first_seq u64, last_seq u64 |
| 8 | `set_limits` | owner | expected_version u64, mint[32], per_tx_max u64, window_cap u64, approval_threshold u64 |
| 9 | `add_destination` | owner | expected_version u64, destination[32] |
| 10 | `remove_destination` | owner | expected_version u64, destination[32] |
| 11 | `add_program` | owner | expected_version u64, program_id[32], discriminator[8], max_outflow u64 |
| 12 | `remove_program` | owner | expected_version u64, program_id[32] |
| 13 | `set_route` | owner | expected_version u64, route_id u16, program_id[32], metas_hash[32], max_slippage_bps u16 |
| 14 | `remove_route` | owner | expected_version u64, route_id u16 |
| 15 | `set_window` | owner | expected_version u64, cooldown_secs u32, max_actions_per_hour u16, hours_start u8, hours_end u8 |
| 16 | `set_attestation` | owner | expected_version u64, mode u8, registrar[32], max_age_secs i64 |
| 17 | `propose_owner` | owner | expected_version u64, new_owner[32], execute_after i64 (zero new_owner = cancel) |
| 18 | `accept_owner` | pending owner | — |
| 19 | `guardian_rotate_owner` | ≥ threshold guardians | new_owner[32], execute_after i64 |
| 20 | `cancel_owner_proposal` | owner | — |
| 21 | `attest` | pinned registrar | code_hash[32], quote_sha256[32], issued_at i64, expires_at i64, seq u64 |
| 22 | `migrate` | owner | — (**reserved; always fails closed with `MigrationNotEnabled`**) |
| 23 | `deposit_spl` | any funder | amount u64 |
| 24 | `execute_spl` | agent (+owner iff over threshold) | amount u64, intent_seq u64, policy_version u64, kind u8 |
| 25 | `withdraw_spl` | owner | amount u64 |

Tags 23–25 are additive (B4/P3): they move SPL Token / Token-2022 balances under
the same owner-signed policy. They do not accept a route or a CPI: an SPL spend
is a single `TransferChecked`, so the only value path is the token transfer.

Every owner mutation (`5..=17`, `20`) takes `expected_version` and bumps
`version` by one. An old signed transaction therefore cannot replay against a
newer policy (design §9.3(c)); `execute` must present the current version.

### 3.1 Account lists (exact; the program does not search for accounts)

```
initialize
  0 owner            signer, writable, payer of all rent
  1 mandate          writable
  2 vault            writable
  3 spend tracker    writable
  4 log anchor       writable
  5 attestation      writable
  6 system program

deposit
  0 depositor        signer, writable
  1 vault            writable
  2 system program

execute
  0 agent_signer     signer
  1 mandate          read-only
  2 vault            writable
  3 spend tracker    writable
  4 destination      writable
  5 owner            must equal mandate.owner; signer iff amount > approval_threshold
  6 attestation      read-only (the AttestationRecord PDA)
  7 route program    executable; required iff route_id != 0xFFFF
  8.. route metas    ≤ 16 accounts; the outer metas flags are hashed

withdraw       0 owner(signer) | 1 mandate | 2 vault(writable) | 3 destination(writable)
freeze         0 signer | 1 mandate(writable)
update_policy  0 owner(signer) | 1 mandate(writable)
set_guardians  0 owner | 1 mandate
log_anchor     0 signer | 1 mandate | 2 log(writable)
set_limits / add_destination / remove_destination / add_program /
remove_program / set_route / remove_route / set_window / set_attestation /
propose_owner / cancel_owner_proposal
               0 owner(signer) | 1 mandate(writable)
accept_owner   0 pending owner(signer) | 1 mandate(writable)
guardian_rotate_owner  0 mandate(writable) | 1.. guardians(signers, ≤ 3)
attest         0 registrar(signer) | 1 mandate | 2 attestation(writable)
migrate        0 owner(signer) | 1 mandate
```

`execute` with `route_id == 0xFFFF` must have **exactly 7 accounts**; extra
accounts without an approved route are rejected (`InvalidInstruction`) rather
than forwarded. This is deny-by-default at the account-list level.

### 3.2 SPL value path (tags 23/24/25)

```
deposit_spl
  0 depositor              signer, writable (payer of vault/vault-token rent)
  1 mandate                read-only
  2 vault                  read-only; writable only to mirror total_deposited
  3 mint                   read-only (SPL Token or Token-2022 mint)
  4 depositor token acct   writable, same mint
  5 vault token account    writable — [b"vault-token", mandate, mint] PDA
  6 token program          SPL Token or Token-2022 (closed set)
  7 associated token prog  the ATA program id (interface-stable; not invoked)
  8 system program
  args: amount u64

execute_spl
  0 agent_signer           signer, read-only
  1 mandate                read-only
  2 vault                  read-only; writable only to mirror total_spent
  3 spend tracker          writable
  4 destination wallet     read-only; must own account 8
  5 owner                  must equal mandate.owner; signer iff above threshold
  6 attestation            read-only
  7 vault token account    writable
  8 destination token acct writable, same mint, owner == account 4
  9 mint                   read-only
 10 token program          SPL Token or Token-2022 (closed set)
  args: amount u64, intent_seq u64, policy_version u64, kind u8

withdraw_spl
  0 owner                  signer, read-only
  1 mandate                read-only
  2 vault                  read-only; writable only to mirror total_withdrawn
  3 vault token account    writable
  4 owner token account    writable, same mint (any authority)
  5 mint                   read-only
  6 token program          SPL Token or Token-2022 (closed set)
  args: amount u64
```

The vault token account is the `[b"vault-token", mandate, mint]` PDA, **not** an
associated token account: its address is derived by this program and its
authority is the `Vault` PDA. Destination accounts are ordinary token accounts;
any account whose owner is the allowlisted wallet and whose mint matches is
accepted, so a wallet may use its ATA or any other token account it owns.

Token-account parsing is hand-written (no `spl-token` crate): the program reads
`mint` (0..32), `owner` (32..64) and verifies the account's owning program is the
token program passed in. Mint decimals are read at offset 44. The token program
is a closed set (`Tokenkeg…` or `Tokenz…`); anything else is
`InvalidInstruction`, so a caller cannot pass a fake token program that reports
a transfer it did not make.

---

## 4. Enforcement order inside `execute`

Every check returns a specific code; nothing is written and no lamport moves
until all of them pass. This order is the audit map.

1. `agent_signer` is a signer and equals `mandate.agent_signer` → `AgentMismatch` (6)
2. `status != Closed` (9); `now < expires_at` (8); if Frozen, only
   `KIND_REDUCE_ONLY` when `policy.reduce_only_on_freeze == 1` (7)
3. `policy_version == mandate.version` → `PolicyVersionMismatch` (10)
4. mint is the native mint (43) and has a `MintLimit` slot → `MintNotAllowed` (15)
5. `amount <= per_tx_max` → `PerTxMax` (20)
6. account 5 equals `mandate.owner` (5); if `amount > approval_threshold` it must
   be a signer → `ApprovalRequired` (22)
7. destination is in the closed allowlist (16) and is not the vault (16)
8. attestation gate: record exists, is owned by this program, `mandate` matches,
   `code_hash == mandate.code_hash` (13), `expires_at > now` (12),
   `now - issued_at <= max_age_secs` (12); SAS mode fails closed (14)
9. route (if any): route id must be owner-approved (18), its program must still
   be allowlisted (17), `max_outflow` respected (20)
10. vault account belongs to this mandate and mint (2/40); read `rent_exempt_min`
11. tracker: `intent_seq > last` (25); cooldown (23); per-hour action rate (36);
    UTC hours window (24); last 24 hourly buckets + amount ≤ `window_cap` (21)
12. **move lamports** (the only outflow): checked subtract/add, vault never below
    `rent_exempt_min` (26/27), no self-transfer (29)
13. write the bucket, `intent_seq`, `last_action_ts`, `actions_this_hour` (same
    instruction → atomic with 12)
14. optional CPI: target must equal the route program and be executable (17),
    ≤ 16 metas (38), vault/mandate/tracker may not appear (37), canonical metas
    hash must equal the owner-pinned hash (19), data = owner-pinned 8-byte
    discriminator ‖ `cpi_data` (≤ 24 bytes)
15. `MANDATE_EVENT|kind=execute|...` log line

Steps 12–14 are inside one instruction: a failing CPI or a failing write reverts
the transfer and the counter together.

### 4.1 Rolling 24 h window

Buckets are keyed by `hour_floor = now - now % 3600`. On each spend the program
sums every bucket with `start >= hour_floor - 23h`, adds the new amount, rejects
if the sum exceeds `window_cap`, then writes the current hour's bucket. There is
no midnight reset and no counter a host can roll back: the state is a PDA.
Equality is allowed (`sum == cap` is a valid spend); `cap + 1` is rejected.

### 4.2 Withdraw (exit guarantee)

`withdraw` is owner-only and deliberately **not** subject to the agent policy:
no per-tx max, no allowlist, no freeze check, no attestation, no tracker. It is
the owner's own money, and it must remain possible when the platform is offline,
the mandate is frozen, expired, or attestation is stale. It only keeps the vault
rent-exempt so the account (and the record) survives.

`deposit` is permissionless: anyone may add funds; no one may take them out
except the owner.

### 4.3 SPL vault rules (tags 23/24/25)

`execute_spl` runs the **same** gate as `execute`, in the same order, through
shared code (`check_agent_and_state` → `check_mint_limit` →
`check_owner_approval` → destination allowlist → attestation → `plan_spend` →
transfer → `commit_spend`):

1. agent signer == `mandate.agent_signer` (6);
2. `status != Closed` (9), `now < expires_at` (8), frozen only for
   `KIND_REDUCE_ONLY` when the owner allowed it (7);
3. `policy_version == mandate.version` (10);
4. the mint is **not** `NATIVE_MINT` (43 — use the lamport instructions) and has
   a `MintLimit` slot (15);
5. `amount <= per_tx_max` (20);
6. account 5 == `mandate.owner` (5), owner signature above the threshold (22);
7. the destination **wallet** (the token account's owner) is in the closed
   allowlist (16), is not the vault PDA (16), and the destination token account
   is not the vault token account (16);
8. attestation: record exists, owned by this program, `mandate` matches,
   `code_hash == mandate.code_hash` (13), `expires_at > now` (12),
   `now - issued_at <= max_age_secs` (12); SAS mode fails closed (14);
9. vault: program-owned, `mandate`/`mint` match (2/40), PDA seeds match (3);
10. vault token account: `[b"vault-token", mandate, mint]` PDA (3), token account
    for this mint (40), authority == `Vault` PDA (2);
11. tracker: `intent_seq > last` (25); cooldown (23); hourly rate (36); UTC
    hours (24); last 24 buckets + amount <= `window_cap` (21);
12. **`TransferChecked`, signed by the `Vault` PDA** — the only token outflow;
13. tracker commit (bucket, `intent_seq`, `last_action_ts`, `actions_this_hour`)
    in the same instruction as 12, so a failed transfer reverts the counter.

`deposit_spl` is permissionless like `deposit`. It creates the per-mint `Vault`
PDA and the `VaultToken` PDA on first use (payer = depositor), then moves the
tokens with `TransferChecked` authorised by the depositor. `deposit_spl` rejects
the native mint (43), an unknown token program (1), a source account for another
mint (40), and a vault token account not controlled by the vault PDA (2).

`withdraw_spl` is owner-only and **not** subject to the agent policy (same exit
guarantee as 4.2): no per-tx max, no allowlist, no freeze/expiry/attestation
check, no tracker mutation. It transfers from the vault token account to any
token account of the same mint, signed by the `Vault` PDA. It stays available
while the mandate is frozen, expired, or its attestation is stale.

`Vault.total_deposited` / `total_withdrawn` / `total_spent` are mirrored for the
SPL vault when the caller passes the `Vault` account writable (the client does).
The authoritative spend state is the `SpendTracker`; the `MANDATE_EVENT` log is
the authoritative history, so a read-only vault is valid and simply skips the
mirror. The mirror is never a value path.

Both `TransferChecked` and `InitializeAccount3` are encoded by hand (tags 12 and
18) — the program has no `spl-token` crate dependency. Token-2022 mints (the
cNGN/USDC class) work through the same code path; a Token-2022 transfer-fee or
transfer-hook extension would change the amount received, which the tracker
does not model (see §11).

---

## 5. Errors (stable; append only)

| # | name | # | name | # | name |
|---|---|---|---|---|---|
| 1 | InvalidInstruction | 17 | ProgramNotAllowed | 33 | SlotCapacity |
| 2 | InvalidAccountData | 18 | RouteNotAllowed | 34 | DuplicateEntry |
| 3 | InvalidPda | 19 | MetasHashMismatch | 35 | InvalidConfig |
| 4 | Unauthorized | 20 | PerTxMax | 36 | ActionRateLimit |
| 5 | OwnerMismatch | 21 | WindowCap | 37 | VaultInCpiForbidden |
| 6 | AgentMismatch | 22 | ApprovalRequired | 38 | CpiAccountInvalid |
| 7 | MandateFrozen | 23 | Cooldown | 39 | LogNotMonotonic |
| 8 | MandateExpired | 24 | OutsideHours | 40 | WrongMint |
| 9 | MandateClosed | 25 | IntentSeqNotMonotonic | 41 | AccountNotWritable |
| 10 | PolicyVersionMismatch | 26 | InsufficientVault | 42 | AttestationSignerNotRegistrar |
| 11 | AttestationMissing | 27 | BelowRentMinimum | 43 | UnsupportedMint |
| 12 | AttestationExpired | 28 | MathOverflow | 44 | GuardianNotAuthorized |
| 13 | AttestationCodeMismatch | 29 | InvalidAmount | 45 | NotSigner |
| 14 | AttestationModeUnsupported | 30 | ReduceOnlyViolation | 46 | NotFound |
| 15 | MintNotAllowed | 31 | TimelockNotElapsed | | |
| 16 | DestNotAllowed | 32 | MigrationNotEnabled | | |

Surfaced as `ProgramError::Custom(n)`. `404`/string errors are never used.

---

## 6. Events

No CPI events are emitted in P2; the audit trail is the log line plus the
`LogAnchor`. Every state change logs one line, stable prefix:

```
MANDATE_EVENT|kind=initialize|mandate=<pk>|owner=<pk>|agent=<pk>|expires_at=<i64>|version=1
MANDATE_EVENT|kind=deposit|mandate=<pk>|mint=<pk>|amount=<u64>
MANDATE_EVENT|kind=execute|mandate=<pk>|mint=<pk>|amount=<u64>|dest=<pk>|seq=<u64>|kind_code=<u8>|version=<u64>
MANDATE_EVENT|kind=withdraw|mandate=<pk>|amount=<u64>|dest=<pk>
MANDATE_EVENT|kind=deposit_spl|mandate=<pk>|mint=<pk>|amount=<u64>
MANDATE_EVENT|kind=execute_spl|mandate=<pk>|mint=<pk>|amount=<u64>|dest=<pk>|seq=<u64>|kind_code=<u8>|version=<u64>
MANDATE_EVENT|kind=withdraw_spl|mandate=<pk>|mint=<pk>|amount=<u64>|dest=<pk>
MANDATE_EVENT|kind=freeze|mandate=<pk>|frozen=<0|1>|by=<pk>
MANDATE_EVENT|kind=update_policy|mandate=<pk>|old_code=<pk>|new_code=<pk>|expires_at=<i64>|version=<u64>
MANDATE_EVENT|kind=set_limits|mandate=<pk>|mint=<pk>|per_tx=<u64>|window=<u64>|approval=<u64>|version=<u64>
MANDATE_EVENT|kind=set_guardians|mandate=<pk>|count=<n>|threshold=<n>|version=<u64>
MANDATE_EVENT|kind=log_anchor|mandate=<pk>|index=<n>|total=<u64>|root=<pk>|slot=<u64>
MANDATE_EVENT|kind=attest|mandate=<pk>|registrar=<pk>|code_hash=<pk>|expires_at=<i64>|seq=<u64>
MANDATE_EVENT|kind=propose_owner|... |kind=accept_owner|... |kind=guardian_rotate_owner|...
MANDATE_EVENT|kind=add_destination|... |kind=remove_destination|... |kind=add_program|...
MANDATE_EVENT|kind=set_route|... |kind=remove_route|... |kind=set_window|...
MANDATE_EVENT|kind=set_attestation|...
```

`log_anchor` stores `(root, event_count, first_seq, last_seq)` in a 168-entry
ring (7 days). `next_index` is program-controlled; `event_count` must strictly
increase, so an anchor cannot be rewritten by replaying an old count. The tx
slot/timestamp are on the anchoring transaction itself.

---

## 7. Invariants (the audit list)

1. **No path moves vault lamports except `execute` and `withdraw`.** Both end in
   `util::move_lamports`, the only lamport mutation in the program, which uses
   checked arithmetic and enforces the rent floor.
2. **`execute` checks every policy field before step 12** (nothing moves first).
3. **Atomic spend:** the bucket write, `intent_seq`, and the transfer are in one
   instruction. A failed CPI or write reverts both.
4. **Monotonic:** `version` (owner mutations) and `intent_seq` (agent actions)
   strictly increase; a replayed signed transaction fails.
5. **Owner authority:** every mutation compares the signer to `mandate.owner`
   (or to `pending_owner` + timelock for `accept_owner`); no platform key exists.
6. **Deny by default:** mints, destinations, programs, routes and instruction
   discriminators are closed sets. Extra accounts without a route are rejected.
7. **No unchecked arithmetic:** every add/sub on a value is `checked_*`; every
   `cast_*` validates discriminator + length + alignment and returns an error
   instead of panicking.
8. **No `unwrap`/`expect`/`panic` on a value path.** (`unwrap_or` on a log
   string in the test fixture is the only such call, and it is not in this
   program.)
9. **CPI cannot touch the vault, mandate or tracker**; the metas hash binds the
   exact account shape the owner approved; the discriminator comes from the
   policy, not the agent.
10. **Withdraw is unconditional** for the owner (exit guarantee, decision #23(d)).
11. **Attestation gates spending, not ownership:** a stale or mismatched record
    blocks `execute`; it can never block `withdraw` or freeze.
12. **Log anchors survive freeze/expiry** (an anchor is not a spend).
13. **SPL outflows are one `TransferChecked` signed by the `Vault` PDA.** No key
    can move the vault token account; `execute_spl` and `withdraw_spl` are the
    only instructions that sign for it, and both end in that one CPI.
14. **One policy, two value paths.** `execute_spl` reuses the native check
    functions and `plan_spend`/`commit_spend`; a policy change can never apply to
    lamports but not to tokens. The tracker is keyed by the actual mint.

### Where an auditor must look
- `processor::execute` steps 4–14 (ordering, one missing check is the bug class).
- `processor::execute_spl` / `deposit_spl` / `withdraw_spl` (SPL account pinning).
- `util::move_lamports` (rent floor, checked math, writability).
- `util::cast_mut/cast_ref` (alignment/length; bytemuck failure handled).
- `processor::parse_token_account` / `read_mint_decimals` (owning program, length,
  mint/owner offsets).
- `processor::plan_spend` / `commit_spend` (counter, cooldown, rate, hours, cap).
- `processor::check_attestation` (freshness, pin, mode fail-closed).
- `processor::guardian_rotate_owner` (threshold count, timelock).
- `processor::log_anchor` (monotonicity, ring index).
- `util::metas_hash` (canonical, order-sensitive, flags included).
- Account-creation PDAs in `initialize` and `deposit_spl` (seeds must match every
  later check).

---

## 8. Deviations from `reports/system-design.md` §6.1 (explicit, for review)

1. **Policy writes are split.** A full `Policy` struct is ~2.8 KB, which cannot
   fit in Solana's 1232-byte transaction. `update_policy` therefore writes the
   scalar/authority fields and `set_limits` / `add_destination` /
   `add_program` / `set_route` / `set_window` / `set_attestation` mutate the
   lists one entry at a time (each owner-signed, each version-bumping). The
   *resulting* account layout is exactly the design's schema.
2. **Buckets are `u64`, not `u128`.** `window_cap` is `u64`; 2^64 lamports is
   far above any real balance, and `u64` avoids 16-byte alignment in `Pod`
   structs while still using `checked_add`.
3. **`intent_seq` lives only in `SpendTracker`** (the design lists it in both
   Mandate and tracker). One authoritative field; `execute` compares the same
   value the counter uses.
4. **Native SOL in P2, SPL added in P3 by tags 23–25.** The `Vault` holds
   lamports for `NATIVE_MINT`; the tracker is mint-keyed and the vault is
   mint-seeded, so an SPL vault is the same `Vault` layout with the token mint
   and a token account whose authority is the vault PDA. `execute` still rejects
   any non-native mint with `UnsupportedMint`; `execute_spl` handles SPL mints.
   No existing instruction or byte changed.
5. **Attestation mode 1 (registrar record) is implemented; mode 2 (SAS) is
   reserved and fails closed.** P4 owns the SAS adapter; the gate logic
   (pin equality + expiry + freshness + subject) is final and already tested.
   The registrar record has the same trust shape as an SAS credential issuer and
   is written only by the owner-pinned registrar key.
6. **Routes are call-only in P2.** A route CPI may not include the vault,
   mandate or tracker, so it cannot move value; value-moving swap routes are P3
   work (they need the route template's account-metas and slippage semantics).
   `max_slippage_bps` and `RouteTemplate.max_outflow` are stored and the latter
   is enforced as an extra amount ceiling.
7. **`reduce_only_on_freeze`** permits `KIND_REDUCE_ONLY` while frozen when the
   owner set the flag. It is a transfer under all the same caps and allowlists.
8. **No rent-reclaim / close instruction yet.** Funds can always be withdrawn;
   account rent stays locked. A `close` path is a P5 lifecycle item.
9. **Timelocks:** guardian-driven rotation requires ≥ 7 days; owner-driven
   rotation may set any `execute_after >= now` (the owner is the authority being
   replaced and can veto until then). Guardians can freeze with one signature
   and can never unfreeze.
10. **`migrate` is a reserved, owner-signed hook that always fails closed**
    (`MigrationNotEnabled`). A reviewed migration is required before mainnet;
    keeping the ABI means A4's client code does not change when it lands.
11. **The SPL vault token account is the `[b"vault-token", mandate, mint]` PDA,
    not an associated token account.** The design's phrase "create the vault ATA"
    is implemented as this PDA (the explicit seed list wins; the two addresses
    cannot be the same). It is created with `SystemProgram::CreateAccount` (owner
    = token program) and `InitializeAccount3` with the `Vault` PDA as authority,
    so no key ever holds it. `deposit_spl` still takes the ATA program account
    for interface stability but does not invoke it.
12. **SPL ledger totals are a mirror.** `Vault.total_*` is updated for SPL only
    when the caller marks the `Vault` account writable; the authoritative counter
    is `SpendTracker` and the authoritative history is `MANDATE_EVENT`. This lets
    the documented `vault(read)` shape work without losing spend accounting.
13. **Token-2022 transfer fees / hooks are not modelled.** `TransferChecked` is
    amount-exact for plain mints (including cNGN's extension set at the time of
    writing). A mint with a transfer fee would debit more than the recipient
    receives while the tracker records the nominal amount; a mint with a transfer
    hook would need extra accounts and fail closed (the CPI rejects). Supporting
    those is a separate, explicit decision.

---

## 9. Deferred to later phases (do not build against these yet)

| Item | Owner | Note |
|---|---|---|
| SAS account read (mode 2) | A1/A2 P4 | replaces the registrar record as the source, same gate |
| ~~SPL token vaults~~ | B4/P3 | **delivered**: tags 23/24/25, `VaultToken` PDA, same tracker (§3.2/§4.3) |
| Token-2022 transfer-fee / hook mints | B4 P4 | needs received-amount accounting and per-mint extension rules (§8 #13) |
| Value-moving route CPIs (swaps) | A3 P3 | account-metas + slippage + `max_outflow` |
| In-program SPL↔SPL / SPL↔SOL fill | B2/B4 | the desk currently builds the two legs outside the mandate |
| Approval HOLD flow | A3/A4 | the program already requires the owner's signature above threshold |
| Close / rent reclaim | A4 P5 | owner-only, must not strand funds |
| Program upgrade authority policy | orchestrator | devnet single key now; mainnet 2-of-3 + 14-day timelock (decision #23) |
| Mainnet | — | blocked on external audit + explicit approval |

---

## 10. Local test contract

`make -C programs/mandate suite` builds both programs, boots a validator with
them preloaded and runs:

- `client/run-tests.mjs` — 82 real transactions/assertions: exactly-at-cap ALLOW, cap+1
  DENY, per-tx max, destination/program allowlists, metas-hash tamper, replay,
  approval threshold, freeze/unfreeze asymmetry, guardian threshold, second
  wallet (c10), agent-cannot-withdraw, log-root tamper, attestation mismatch and
  expiry, SAS fail-closed, expiry, owner rotation timelock, reserved migrate.
- `client/e2e-local.mjs` — the six-step script-driven run with signatures.

SPL vault suite (local validator, no devnet):

```bash
cargo build-sbf --manifest-path programs/mandate/Cargo.toml
solana-test-validator --reset --quiet --ledger /tmp/mandate-spl-ledger \
  --rpc-port 18999 --gossip-port 18900 --faucet-port 18997 \
  --dynamic-port-range 18910-18960 \
  --bpf-program 7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8 \
    programs/mandate/target/deploy/mandate.so
node programs/mandate/tests/spl/run-spl-tests.mjs --url http://127.0.0.1:18999
```

`tests/spl/run-spl-tests.mjs` — 36 assertions: SPL mint + ATAs, vault PDA and
`VaultToken` PDA creation on first deposit, deposit `WrongMint`/bad-token-program
denials, `execute_spl` at per-tx max, per-tx+1 DENY, non-allowlisted destination
DENY, destination-mint mismatch DENY, agent mismatch DENY, replay DENY, rolling
cap equality ALLOW and cap+1 DENY, approval threshold (missing signature DENY,
co-signed request passes the gate), freeze DENY, stranger-withdraw DENY,
owner-withdraw-while-frozen ALLOW, and the same flow on a Token-2022 mint.
Evidence: `tests/spl/out/spl-tests.{txt,json}` (or `--out DIR`).

Evidence: `evidence/A2/02-local-tests.txt`, `03-e2e-local.txt`,
`local-tests.json`, `e2e-local.json`.

The devnet run (`client/e2e-devnet.mjs`) is the same flow with explorer links;
it depends only on the free devnet faucet.

---

## 11. SPL vault notes and limits (B4/P3)

**Trust shape.** The `VaultToken` account is controlled by the `Vault` PDA; the
PDA signs only inside `execute_spl` (policy-checked) and `withdraw_spl`
(owner-signed). There is no other signing path, so the agent key can never move
the token balance directly.

**Destination semantics.** The allowlist is a wallet allowlist. `execute_spl`
takes both the destination wallet and its token account, and requires
`token_account.owner == destination_wallet`; the allowlist is checked on the
wallet. A caller cannot redirect the transfer to a different wallet by passing
someone else's token account: the declared wallet, the account owner, and the
allowlisted key must all agree.

**Token program set.** `TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA` (SPL Token)
and `TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb` (Token-2022). The mint and every
token account must be owned by the token program passed in, so a fake program
cannot fake a transfer.

**Decimals.** `TransferChecked` needs the mint's decimals; they are read from the
mint account (offset 44) on every call and are not stored in the policy. Amounts
in `MintLimit` and `SpendTracker` are base units of that mint. A policy slot is
bound to a mint, so SOL (9 dp) and a 6 dp stablecoin can coexist without unit
confusion; clients must not reuse a lamport amount for a token.

**Native mint.** `deposit_spl` / `execute_spl` / `withdraw_spl` reject
`NATIVE_MINT` with `UnsupportedMint` (43). Wrapped SOL is a real SPL mint, but a
second vault for the same namespace would be ambiguous; use the lamport
instructions. To move SPL value into/out of SOL, the desk builds the swap
outside the mandate (a value-moving route is P3, §9).

**Native mint in a policy slot.** `set_limits` can still add any mint, including
`NATIVE_MINT` or a mint with no vault. `execute_spl` then fails at the vault/token
pins (2/3/40), and `execute` fails at 43 for non-native mints. A limit slot alone
never authorises a spend.

**Rent and account creation.** First `deposit_spl` pays ~0.0022 SOL of rent
(vault + vault-token). The depositor pays; the accounts are PDAs, so the rent is
not recoverable by the depositor, and there is no close path yet (§8 #8). A
griefer can pre-fund a `VaultToken`/`Vault` PDA address with 1 lamport and block
that (mandate, mint) pair from first deposit; the owner can still use another
mint or the lamport path. This is the same griefing class as any PDA
`CreateAccount` and is not a fund-loss path.

**Token-2022 extension caveat.** The cNGN mint carries metadata pointer, permanent
delegate and freeze authority. Metadata/permanent-delegate do not change
`TransferChecked`'s amount semantics; freeze authority can freeze the vault token
account, which makes spends fail closed (the whole instruction reverts, including
the tracker write) but never blocks `withdraw_spl` from being attempted. A
transfer fee or transfer hook would change the amount received or the account
set; those are not modelled (§8 #13). The issuer's permanent delegate is a
separate, larger trust assumption than the mandate: it can move cNGN from any
account without a signature, including the vault. The honest claim remains "the
agent's key cannot exceed your limits", not "no one can touch the balance".

**Not deployed.** This is a local-validator implementation. The devnet upgrade
needs ~0.63 SOL for the buffer and is explicitly out of scope for B4.

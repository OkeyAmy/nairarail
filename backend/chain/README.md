# Chain adapter (B2)

`chaind.mjs` is a small Node 22 HTTP service that owns the desk keypair and
builds / submits the one atomic USDC → cNGN fill on **Solana devnet**. It never
exposes a key and never signs for the protected owner wallet (`At62…`).

## Run

```bash
# from the repo root
node backend/chain/chaind.mjs
# → http://127.0.0.1:8791
```

`backend/chain/node_modules` is a symlink to
`programs/mandate/client/node_modules` so `@solana/web3.js` resolves without a
second install. `fill.mjs` also falls back to an absolute `createRequire` path
if the symlink is missing.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `NR_CHAIN_HOST` | `127.0.0.1` | Bind host |
| `NR_CHAIN_PORT` | `8791` | Bind port |
| `NR_CLUSTER` | `devnet` | Must be `devnet`; the service refuses anything else |
| `NR_RPC` | `https://api.devnet.solana.com` | Devnet RPC |
| `NR_USDC_MINT` | `4zMMC9…ncDU` | Circle devnet USDC (classic SPL) |
| `NR_CNGN_MINT` | `HfJW…5sg` | cNGN devnet (Token-2022) |
| `NR_DESK_KEYPAIR` | `/tmp/giro-recipient.json` | Desk co-signer |
| `NR_DESK_WALLET` | `DxFV…H72u` | Must match the keypair |
| `NR_TEST_PAYER_KEYPAIR` | `/tmp/giro-test.json` | Dev-only payer signer |
| `NR_DEV_MODE` | `1` | Enables `sign_payer` |
| `NR_MAX_FILL_USDC` | `50000000` | Hard cap per fill (50 USDC) |
| `NR_SIMULATE` | `1` | Simulate before returning a built tx |
| `NR_CONFIRM_TIMEOUT_MS` | `60000` | Confirmation budget |
| `NR_AGENT_MODE` | `payer` | Default for `/build-fill`: `payer` or `vault` |
| `NR_MANDATE` | — | Vault mode: mandate account |
| `NR_AGENT_KEYPAIR` | — | Vault mode: mandate agent signer (server-side) |
| `NR_OWNER` | — | Vault mode: mandate owner (read-only account) |
| `NR_VAULT_TOKEN` | derived | Vault mode: must equal `vault-token` PDA if set |
| `NR_TRACKER` | derived | Vault mode: must equal the spend-tracker PDA if set |
| `NR_ATTESTATION` | derived | Vault mode: must equal the attestation PDA if set |
| `NR_MANDATE_POLICY_VERSION` | on-chain | Vault mode: policy version when the request omits `policy_version`; otherwise the mandate account is read |

## Endpoints

All amounts are integer base units (6 decimals). Memo/leg amounts are decimal
strings. Errors are `{ok:false, code, message, detail?}` with no stack traces.

### `GET /health`

```bash
curl -s localhost:8791/health
```

`{ok, cluster, rpc, desk, usdc_mint, cngn_mint, decimals, dev_mode,
sign_payer_available, agent_mode, vault_configured, mandate, agent,
vault_token, tracker, attestation, owner, simulate, max_fill_usdc}`. No RPC
call.

### `GET /balances?wallet=`

```bash
curl -s "localhost:8791/balances?wallet=DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"
```

`{ok, wallet, usdc, cngn, sol, sol_ui, decimals, cluster}`. `sol` is lamports;
`sol_ui` is a formatted string. A missing token account reads `"0"`.

### `POST /build-fill`

```bash
curl -s localhost:8791/build-fill -H 'content-type: application/json' -d '{
  "payer":"2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3",
  "desk":"DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u",
  "recipient":"8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv",
  "usdc":100000, "cngn":137200000, "rate_micro":1400000000, "nonce":"q_1"
}'
```

Builds one unsigned transaction:

1. create the desk USDC ATA if missing (payer pays rent);
2. create the recipient cNGN ATA if missing (payer pays rent);
3. USDC `TransferChecked` payer → desk;
4. cNGN `TransferChecked` desk → recipient;
5. SPL Memo with the receipt JSON.

Returns `{ok, tx_base64, memo, memo_json, memo_hash, blockhash,
last_valid_block_height, legs, created, simulation, cluster}`. The payer is fee
payer, the desk is a required signer, and the transaction is serialized with
`requireAllSignatures:false`.

It refuses before touching RPC: a foreign desk, the protected owner wallet, a
fill above `NR_MAX_FILL_USDC`, or bad amounts. It then checks the payer's USDC
and the desk's cNGN balance and simulates.

#### Vault mode (`"mode":"vault"`)

The agent spends from the mandate's USDC vault; **the payer never signs**.

```bash
curl -s localhost:8791/build-fill -H 'content-type: application/json' -d '{
  "mode":"vault",
  "desk":"DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u",
  "recipient":"8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv",
  "usdc":100000, "cngn":140000000, "rate_micro":1400000000, "nonce":"q_v1"
}'
```

The one transaction contains:

1. `execute_spl` on the mandate program — the agent authorises the vault PDA to
   `TransferChecked` USDC from `vault-token` into the desk's USDC ATA;
2. cNGN `TransferChecked` desk → recipient;
3. SPL Memo with the vault receipt JSON.

`payer` is optional and ignored for signing. The agent is the fee payer and the
only required signers are the agent and the desk. `policy_version` comes from
the request, else `NR_MANDATE_POLICY_VERSION`, else the mandate account;
`intent_seq` is read from the spend tracker and incremented unless the request
supplies one. The builder verifies the on-chain mandate agent, owner and status
before building.

Vault mode requires the desk USDC ATA and the recipient cNGN ATA to exist: the
three instructions already fill the 1232-byte envelope, so no ATA creation can
be added. Missing token accounts are `VALIDATION` with `detail.missing`. If the
mandate configuration is absent, the response is `503 VAULT_NOT_CONFIGURED`
with the missing variable names.

The memo is:

```json
{"v":1,"kind":"usdc-cngn-fill","mode":"vault","mandate":"…","agent":"…",
 "owner":"…","desk":"…","recipient":"…","usdc":"100000","cngn":"140000000",
 "decimals":6,"nonce":"q_v1","ts":"2026-11-28T12:00:00.000Z"}
```

The USDC leg is a CPI inside `execute_spl`, so `/verify-receipt` reads
`meta.innerInstructions` in vault mode and checks the vault-token PDA as the
source. The rate is not repeated in the memo (size); it is bound by the quote.

### `POST /submit-fill`

```bash
curl -s localhost:8791/submit-fill -H 'content-type: application/json' \
  -d '{"tx_base64":"<from build>","sign_payer":true,"last_valid_block_height":123}'
```

Before signing, `inspectFillTx` re-derives every account from the memo and
refuses (`SIGNING_REFUSED`) unless the transaction is exactly: ≤1 desk-USDC ATA
create, ≤1 recipient-cNGN ATA create, one USDC transfer payer → desk, one cNGN
transfer desk → recipient, one memo that binds both amounts. Unknown programs,
extra instructions, changed destinations or mismatched amounts are refused.

It then signs with the desk key, optionally with the dev payer
(`sign_payer:true` **and** `NR_DEV_MODE=1`), sends, confirms, re-reads the
transaction and returns `{txid, slot, memo, memo_hash, legs, checks, balances
{payer, desk, recipient}}`.

With `"mode":"vault"` (or a transaction that contains the mandate program),
`inspectVaultFillTx` instead requires exactly one `execute_spl` that spends the
configured mandate's vault into this desk, one cNGN transfer, and one vault
memo. The adapter then signs with the **agent + desk**; `sign_payer` is
`VALIDATION`. `POST /submit-fill` auto-detects vault transactions when `mode` is
omitted. The response carries `mode:"vault"`, `mandate`, `agent`, `owner`,
`vault_token`, `policy_version`, `intent_seq` and
`balances:{vault:{usdc}, desk, recipient}`.

**Once `sendRawTransaction` returns a signature the transaction may have landed,
so a later failure is never a plain 502.** If confirmation, the post-read, the
memo check or a balance fetch fails after send, the response is **HTTP 200** with

```json
{"ok": false, "code": "UNKNOWN_OUTCOME", "status": "unknown",
 "txid": "…", "message": "…", "detail": {"txid": "…"}}
```

so the API/worker can persist the txid and mark the payout `unknown` without
retrying. A *confirmed* on-chain `err` is definitive (nothing moved, atomically)
and returns HTTP 200 with `code: "CHAIN_ERROR"`, `status: "failed"` and the same
`txid`.

### `POST /verify-receipt`

```bash
curl -s localhost:8791/verify-receipt -H 'content-type: application/json' \
  -d '{"txid":"<sig>","memo_hash":"<sha256>"}'
```

Re-reads the transaction and recomputes `sha256(memo)`, parses both
`transferChecked` legs by mint, checks the ATAs against the memo wallets and
returns `{ok, memo, memo_hash, hash_ok, legs, slot, checks, err}`.

## Receipt memo

```json
{"v":1,"kind":"usdc-cngn-fill","payer":"…","desk":"…","recipient":"…",
 "usdc":"100000","cngn":"137200000","decimals":6,"rate":"1372",
 "rate_micro":"1400000000","nonce":"q_1","ts":"2026-11-28T12:00:00.000Z"}
```

`memo_hash = sha256(memo)` over the exact JSON string. `rate_micro` is the
source rate the desk quoted (pre-spread); `rate` is cNGN per USDC for the actual
fill.

## Error codes

| Code | HTTP | Meaning |
|---|---|---|
| `VALIDATION` | 400 | Bad input, missing signature, expired blockhash |
| `SIGNING_REFUSED` | 403 | Not a fill this desk will co-sign (incl. `At62…`) |
| `NOT_FOUND` | 404 | No such route / transaction |
| `INSUFFICIENT_USDC` | 400 | Payer USDC below the fill |
| `DESK_INVENTORY` | 409 | Desk cNGN below the payout |
| `SIMULATION_FAILED` | 422 | Preflight/transaction simulation failed |
| `VAULT_NOT_CONFIGURED` | 503 | Vault mode requested but `NR_MANDATE`/`NR_AGENT_KEYPAIR`/`NR_OWNER` missing or not matching the mandate |
| `CHAIN_ERROR` | 502 / 200 | 502 = send failed, nothing landed; 200 = confirmed on-chain failure (`status:"failed"`, carries `txid`) |
| `UNKNOWN_OUTCOME` | 200 | Sent but unconfirmed/unreadable; **never retry blindly**, the body carries `txid` |

## Tests

```bash
python3 -m pytest backend/tests/chain -q          # offline probes + live reads (auto-skip)
NR_E2E=1 python3 -m pytest backend/tests/chain/test_e2e_fill.py -q   # one 0.1 USDC devnet fill
NR_E2E=1 python3 -m pytest backend/tests/chain/test_e2e_vault_fill.py -q -s  # vault mode
node backend/tests/chain/fill_probe.mjs build     # build only, no send
node backend/tests/chain/fill_probe.mjs vault-build  # vault shape, no send
node backend/tests/chain/fill_probe.mjs vault-inspect
node backend/tests/chain/vault_e2e_probe.mjs info    # fund/attest helpers for the e2e
```

The offline tests build with fixed keys/blockhash, assert the memo hash and
legs, and prove the inspector refuses tampered transactions. No secret is
printed. Devnet only; no mainnet path.

## Verified devnet vault fill

One autonomous vault-mode fill from the mandate `3yPe…oNZy` (agent
`H26v…kWLS`, owner `eawt…Ygq`) moved **0.1 USDC** from the vault token account
`8Ps3…AU4G` to the desk and **140 cNGN** from the desk to
`8xkL…jgNv` in one transaction, signed only by the agent and the desk:

- txid: `3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y`
- slot: `527227724`
- memo: `{"v":1,"kind":"usdc-cngn-fill","mode":"vault",…,"usdc":"100000","cngn":"140000000"}`
- explorer: `https://explorer.solana.com/tx/3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y?cluster=devnet`

The same file is saved at `backend/tests/chain/vault_fill_txid.txt`.

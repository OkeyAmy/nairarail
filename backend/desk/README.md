# Desk (B2)

`DeskService` is the RFQ counterparty for USDC → cNGN. It quotes a firm price,
builds one atomic fill through the chain adapter, co-signs the cNGN leg, and
tracks inventory and P&L.

It is **not a custodian**. It only signs a transaction that pays it USDC and
spends its cNGN in the same transaction, and the chain adapter re-inspects every
transaction before signing.

## Rate sourcing

The desk has **no rate of its own**. Every quote calls a
`backend.integrations.rates.RateSource`:

```python
from backend.chain import ChainClient
from backend.desk import DeskService
from backend.integrations.rates import rate_source_from_env

desk = DeskService(ChainClient(), rate_source=rate_source_from_env())
desk.sync()                     # reconcile inventory from chain balances

q = desk.quote(100_000)         # 0.1 USDC
# q["rate_micro"]      source rate, micro NGN/USD (pre-spread)
# q["rate_out_micro"]  source rate after the desk spread
# q["amount_out_cngn"] amount_in_usdc * rate_out_micro // 1e6
# q["source"], q["at"], q["expires_at"], q["stale"]   rate provenance
```

- `rate_out_micro = rate_micro * (10_000 - spread_bps) // 10_000`, integer math.
- A **stale** rate is never quoted firm: `RATE_UNAVAILABLE`.
- A rate older than `max_rate_age_s`, or one whose observation window has
  expired, is refused with `RATE_UNAVAILABLE`.
- `DeskConfig` does not contain `rate_micro`, and `desk.configure(rate_micro=…)`
  is rejected. `1400` exists only as the **fixed** source fallback read by
  `rate_source_from_env()` (`NR_RATE_NGN_PER_USD`).

`DeskService(config)` also accepts B1's `backend.config.Config`; it maps the
policy fields and builds the configured source (`fixed` or `jupiter`).

### Source selection (no silent fallback)

`DeskService` builds its default source from the process environment, with B1's
`Config` taking precedence field by field:

1. `config.rate_source`, `config.rate_ttl_s`, `config.rate_max_stale_s`,
   `config.rate_ngn_per_usd` when a `Config` is passed;
2. otherwise `NR_RATE_SOURCE`, `NR_RATE_TTL_S`, `NR_RATE_MAX_STALE_S`,
   `NR_RATE_NGN_PER_USD` from `os.environ` (so a loaded `.env` counts);
3. default `fixed` only when `NR_RATE_SOURCE` is genuinely absent.

`NR_RATE_SOURCE=jupiter` always produces a `JupiterRateSource`. The desk builds
it **without** the fixed fallback, so a Jupiter outage yields
`RATE_UNAVAILABLE` — never a firm quote priced at 1,400. In payer mode the
memo's `rate_micro` is the source rate the desk quoted (pre-spread);
`rate_out_micro` is what the payer receives. Vault-mode memos omit the rate for
envelope size; the amounts bind the same price.

The e2e rate is covered by a test: source `1_428_478_368` + 200 bps →
`1_399_908_800` (integer math), 0.1 USDC → `139_990_880` cNGN.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `NR_RATE_SOURCE` | `fixed` (bare `DeskService`) | `fixed` or `jupiter`. B1's `Config` defaults to `jupiter`. |
| `NR_RATE_NGN_PER_USD` | `1400` | Fixed-source fallback, whole NGN per USD |
| `NR_RATE_TTL_S` | `30` | Source cache TTL |
| `NR_RATE_MAX_STALE_S` | `300` | Also the desk's `max_rate_age_s` |
| `NR_SPREAD_BPS` | `200` | Desk spread applied over the source rate |
| `NR_MAX_PAYOUT_USDC` | `5000000` | Max fill size (base units; 5 USDC) |
| `NR_MIN_PAYOUT_USDC` | `10000` | Min fill size (0.01 USDC) |
| `NR_QUOTE_SLIPPAGE_BPS` | `50` | `min_out_cngn` tolerance |
| `NR_QUOTE_TTL_S` | `45` | Firm quote window |
| `NR_DESK_WALLET` | devnet desk | Desk wallet (must match the chain adapter) |
| `NR_DESK_PAUSED` | `0` | Start paused |
| `NR_DESK_AUTO_SYNC` | `1` | Sync inventory from chain on first quote |
| `NR_AGENT_MODE` | `payer` | Default build/submit mode: `payer` or `vault` |
| `NR_CHAIN_URL` | `http://127.0.0.1:8791` | Chain adapter |

## API

| Call | Returns |
|---|---|
| `quote(amount_in_usdc)` | quote dict (see above) or `DeskError` |
| `build(payer, recipient, quote, *, mode=None)` | chain `build-fill` envelope + `mode` + `quote` echo |
| `submit(signed_tx, *, sign_payer=False, mode=None)` | settled fill, `inventory`, `pnl` |
| `state()` | `usdc`, `cngn`, `rate_micro`, `spread_bps`, `max_usdc`, `paused`, `agent_mode`, `updated_at` (+ rate/inventory/P&L) |
| `sync()` / `pause()` / `resume()` / `configure(**policy)` | — |

`build` accepts a plain dict **or** B1's `Quote` object (`quote_id` and
`expires_at_epoch` are read through its aliases).

## Vault mode

`mode="vault"` (or `NR_AGENT_MODE=vault`) tells the chain adapter to spend from
the mandate's USDC vault. The payer is still passed to `build()` by the API, but
it is not a signer: the adapter builds `execute_spl` (agent) + cNGN
`TransferChecked` (desk) + memo and signs only with the agent and desk.
`submit(..., sign_payer=True, mode="vault")` is rejected locally with
`VALIDATION`.

`state()["agent_mode"]` reports the configured default. A missing mandate
configuration surfaces as `VAULT_NOT_CONFIGURED` (the chain adapter's 503).

## Errors

`DeskError` with `code`, `message`, `detail`:

`VALIDATION`, `OVER_CAP`, `DESK_PAUSED`, `DESK_INVENTORY`, `QUOTE_EXPIRED`,
`RATE_UNAVAILABLE`, `INSUFFICIENT_USDC`, `SIMULATION_FAILED`, `CHAIN_ERROR`,
`UNKNOWN_OUTCOME`, `NOT_FOUND`, `VAULT_NOT_CONFIGURED`.

`UNKNOWN_OUTCOME` and `CHAIN_ERROR` carry the payout into a non-retryable state;
the desk does not touch inventory on failure. When the chain adapter returns a
post-send `UNKNOWN_OUTCOME` (HTTP 200, `ok:false`), the desk raises a
`DeskError` whose `.detail["txid"]` (and `.txid` alias) holds the signature, so
the API can persist it and mark the payout `unknown`.

## P&L

`submit()` applies one fill exactly once per txid: USDC in, cNGN out, fee in
USDC terms (`amount_in * spread_bps // 10_000`), volume counters and
`last_txid`. Duplicate submission of the same txid is ignored.

All amounts are integer base units (6 dp); all rates are integer micro NGN/USD.
No floats.

## Tests

```bash
python3 -m pytest backend/tests/desk -q
```

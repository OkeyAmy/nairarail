# B5 — public receipt, console, metrics

Owned by B5. Reads SQLite read-only; never writes, never signs, never touches
mainnet. Mounted by `backend/api/app.py` through the package-level `router`.

## Routes

| Method | Path | What |
|---|---|---|
| GET | `/v1/public/receipts/{id}` | public receipt JSON, no auth; looks up by receipt id, payout id or txid |
| GET | `/r/{id}` | HTML receipt; recomputes the memo SHA-256 in Python and checks `NR_CHAIN_URL /verify-receipt` |
| GET | `/v1/metrics` | counters from SQLite |
| GET | `/v1/public/metrics` | same counters, alias (see note below) |
| GET | `/console` | local dev harness only; 404 unless `NR_ALLOW_DEV_AUTH=1` |

## States on `/r/{id}`

`verified` — the stored memo, the Python recompute, the chain memo and the chain
hash all agree, and the transfer legs match.

`mismatch` — any hash, memo or leg difference, a chain `ok:false`, or a receipt
with no memo. Partial or missing evidence never yields `verified`.

`not-found` — no row in the store (HTTP 404) or the chain has no such txid.

`unavailable` — the chain verifier is unreachable, times out, or returns 5xx.
The stored amounts are still shown, labelled as not chain-verified.

The store's `verified` flag is a hint only and is not displayed as proof.

## Metrics shape

```json
{
  "ok": true,
  "available": true,
  "db": "backend/var/nairarail.db",
  "payees": 2,
  "quotes": 3,
  "payouts": {"total": 4, "by_status": {"settled": 2, "failed": 1, "held": 1}},
  "receipts": 3,
  "volume_usdc": "6",
  "volume_cngn": "8,400",
  "volume_usdc_base": 6000000,
  "volume_cngn_base": 8400000000,
  "cluster": "devnet",
  "dev_mode": true,
  "generated_at": "..."
}
```

Volume counts payouts with status `settled` (`paid`/`completed` accepted too).
If `NR_DB` is missing the response is `200` with `available:false` and zeros;
it is not an error. If the schema has no `status` column, all payouts count.

## Console (opt-in dev harness)

Plain HTML/JS, no build step, no dependencies. The page is **not served by
default**: `/console` returns `404` with a "local dev harness" notice unless
`NR_ALLOW_DEV_AUTH=1`. This flag is separate from the API's `NR_DEV_MODE`; the
console also needs `NR_DEV_MODE=1` for `X-Dev-Payer` calls to succeed.

The payer is **fixed by the server** from `NR_TEST_PAYER` (a public devnet test
wallet; invalid or missing values fall back to the verify-stack test payer). It
is rendered as static text, cannot be typed or overridden by a query string, and
is the only value sent as `X-Dev-Payer`. Every page state is labelled
"dev harness · devnet only · test funds".

It calls `GET/POST /v1/payees`, `POST /v1/quotes`,
`POST /v1/payouts {auto_submit:true}` and `GET /v1/receipts/{id}`. Amounts are
converted to integer base units with string/BigInt math, never floats. The
default recipient is the devnet test wallet from `evidence/verify-stack`.

## Environment

`NR_DB` (default `backend/var/nairarail.db`), `NR_CHAIN_URL` (default
`http://127.0.0.1:8791`), `NR_CLUSTER`, `NR_USDC_MINT`, `NR_CNGN_MINT`,
`NR_PUBLIC_CHAIN_TIMEOUT` (seconds, default 5). Console only:
`NR_ALLOW_DEV_AUTH=1` (required to serve it) and `NR_TEST_PAYER` (fixed payer).

Dependencies: `fastapi`, `httpx`, `jinja2`. They are listed in
`backend/public/requirements.txt`; note that B1's `backend/requirements.txt`
does not currently list `jinja2`.

## Tests

```
python -m pytest backend/tests/public -q
```

No devnet and no network: a fake chain function and a temp SQLite database.

## Note: `/v1/metrics` ownership

B1 registers its own `/v1/metrics` in `backend/api/routes_core.py` before
mounting this package, and FastAPI resolves duplicate paths first-registered
first, so in the assembled app B1's counters answer `/v1/metrics`. B5's route
is still defined (contract §9) and answers when mounted alone. `/v1/public/metrics`
always reaches B5's counters. To make the contract shape the default, B1 should
drop its route or mount B5's router first.

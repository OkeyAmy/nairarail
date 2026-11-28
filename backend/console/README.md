# Console — local dev harness (opt-in)

`/console` is a test harness for the dev-mode API, not a product surface.

## Gate

The page is served **only** when `NR_ALLOW_DEV_AUTH=1`. Otherwise both
`/console` and `/console/` return `404` with a short "local dev harness" notice.
Nothing about the harness is served or described beyond that notice.

`NR_ALLOW_DEV_AUTH` is separate from B1's `NR_DEV_MODE`. The API's dev auth still
requires `NR_DEV_MODE=1`; the console shows a warning when it appears disabled.

## Payer

There is no payer input. The server fixes the payer from `NR_TEST_PAYER` (a
public devnet wallet address) and sends only that value as `X-Dev-Payer`.
Missing or invalid values fall back to the verify-stack test payer
`2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3`. Query strings and client storage
cannot change it.

The displayed payer must match the keypair behind `NR_TEST_PAYER_KEYPAIR`, or
auto-submit will act as a different devnet wallet than the page claims.

## Labelling

The page title, banner, status line and response/log headings all say
"dev harness", "devnet only" and "test funds". The pay button is
"Pay (test funds)".

## Flow

`GET/POST /v1/payees` → `POST /v1/quotes` → `POST /v1/payouts {auto_submit:true}`
→ `GET /v1/receipts/{id}`, then links to `/r/{id}`. Amounts use integer base
units (6 decimals) via string/BigInt math.

## Tests

```
python -m pytest backend/tests/public -q
```

Covers 404 when the flag is off, 200 when on, the fixed read-only payer, the
dev-harness labels, and that a `?payer=` query cannot override the payer.

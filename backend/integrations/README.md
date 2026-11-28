# Integrations (B7)

Rate source, cNGN redemption boundary, in-process events and notification
sinks for NairaRail.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `NR_RATE_SOURCE` | `fixed` | `fixed` or `jupiter` (read-only mainnet quote) |
| `NR_RATE_NGN_PER_USD` | `1400` | Whole NGN per USD; converted to integer micro |
| `NR_RATE_TTL_S` | `30` | Jupiter quote cache TTL |
| `NR_RATE_TIMEOUT_S` | `5` | Jupiter HTTP timeout |
| `NR_RATE_MAX_STALE_S` | `300` | How long a last-good Jupiter rate may be served as `stale` |
| `NR_RATE_PROBE_USDC` | `10000000` | Probe size in USDC base units (10 USDC) |
| `NR_JUPITER_QUOTE_URL` | `https://lite-api.jup.ag/swap/v1/quote` | Override the quote endpoint (tests) |
| `NR_REDEMPTION_PROVIDER` | `disabled` | `disabled` or `issuer` |
| `NR_CNGN_ISSUER_API_KEY` | unset | Issuer merchant key (never log or commit) |
| `NR_CNGN_ISSUER_BASE_URL` | `https://api.cngn.co` | Issuer API base |
| `NR_CNGN_ISSUER_MERCHANT_VERIFIED` | `0` | Set only after the issuer confirms the merchant account |
| `NR_CNGN_ISSUER_KYC_VERIFIED` | `0` | Set only after KYC completes |
| `NR_WEBHOOK_URL` | unset | Optional event/notification webhook |

## Usage

```python
from backend.integrations import (
    Event, EventBus, WebhookDispatcher, build_notifier,
    rate_source_from_env, redemption_provider_from_env,
)

rates = rate_source_from_env()
quote = rates.get_rate()          # RateQuote(rate_micro, source, at, expires_at, stale)
if quote.stale:
    ...                           # do not back a firm quote without widening/held

bus = EventBus()
if (url := ...):                  # optional durable sink
    WebhookDispatcher(url).attach(bus)
bus.subscribe(build_notifier().notify)

bus.publish(Event.create("payout.settled", {
    "payout_id": "pay_1",
    "amount_in_usdc": 5_000_000,
    "amount_out_cngn": 7_000_000_000,
    "txid": "...",
}, key="pay_1:settled"))
```

Redemption is deliberate: `DisabledProvider` raises
`REDEMPTION_COMING_SOON`, and `IssuerProvider` raises `NOT_CONFIGURED` until an
issuer merchant account, key with the Redeem permission and KYC exist. Nothing
here simulates a bank payout.

## Boundaries

- Mainnet is **read-only**: Jupiter is a `GET /quote`, no signing, no
  transaction, no key material.
- Money is integer base units; rates are integer micro NGN per USD. No floats.
- Events are process-local. Durable delivery belongs to B3/B8.
- Tests: `python3 -m pytest backend/tests/integrations -q`.

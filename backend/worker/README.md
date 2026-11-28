# Worker (B3)

The worker is the part that acts without a human: it finds due schedules, asks
the desk for a firm quote, builds (or submits) the payout, **holds** it when a
payer rule says hold, and notifies. It never retries a payout whose outcome is
`unknown`.

It talks to the API over the HTTP contract in [`../INTERFACE.md`](../INTERFACE.md)
(`X-Dev-Payer` in dev mode) and imports nothing from `backend.core` /
`backend.api` / `backend.desk`. That keeps it runnable while those layers change.

## Run

```bash
# one pass, prints one JSON summary on stdout
python -m backend.worker --once

# keep running every 60 s
python -m backend.worker --interval 60

# evaluate without building or advancing anything
python -m backend.worker --once --dry-run

# manage schedules (worker owns its own schedule file)
python -m backend.worker --add-schedule \
  --payer <wallet> --payee-id <payee_id> \
  --amount-usdc 0.1 --cadence weekly --due-at 2026-11-28T09:00:00Z \
  --schedule-auto-submit
python -m backend.worker --list-schedules
python -m backend.worker --remove-schedule <id>
```

Exit codes: `0` pass, `1` the pass reported errors / a mutation failed,
`2` usage, `3` the API is unreachable.

## Schedule model

`Rule` in the contract carries caps and an allowlist but no cadence, amount or
payee. Those live in the worker's own state file
(`NR_WORKER_STATE`, default `backend/worker/var/state.json`):

```json
{
  "version": 1,
  "schedules": {
    "sch_...": {
      "id": "sch_...", "payer": "...", "payee_id": "...",
      "amount_in_usdc": 100000, "cadence": "weekly",
      "due_at": "2026-11-28T09:00:00Z", "active": true,
      "auto_submit": false, "defer_until": null, "attempts": 0
    }
  },
  "runs": {"sch_...@2026-11-28T09:00:00Z": {"state": "done", "outcome": "built"}},
  "holds": [],
  "notified_unknown": {}
}
```

Cadences: `once`, `daily`, `weekly`, `monthly`. Missed occurrences while the
worker was down are skipped, not burst-paid.

## Decision order

1. Rule exists, is not expired, allows the payee.
2. Amount within the per-payout cap and the weekly cap (Monday 00:00 UTC;
   `built/signed/submitted/settled/unknown` all count as committed).
3. Desk not paused (otherwise **defer**). Inventory is *not* pre-checked — a
   desk may sync lazily, so an idle `/v1/desk/state` can read 0; the quote is the
   authority and `DESK_INVENTORY` from it defers.
4. Quote; quote not expired; rate `>= min_rate_micro`; `amount_out >= min_out`.
5. Build; `auto_submit` only when the schedule asks, `NR_WORKER_AUTO_SUBMIT=1`,
   and the amount is at or below the approval threshold.

`held` reasons: `RULE_MISSING`, `RULE_EXPIRED`, `PAYEE_NOT_ALLOWED`, `OVER_CAP`,
`WEEKLY_CAP`, `RATE_TOO_LOW`, plus any non-retryable API code. A held occurrence
is consumed and notified; the payer decides what to do.

## Never blind-retry

- The run key `schedule_id@due_at` is written as `started` **before** money can
  move. If the process dies, the next pass marks it `uncertain`, notifies once,
  advances the schedule, and does not re-submit.
- A retryable failure *before* submission (desk inventory, RPC 5xx, paused desk)
  becomes `deferred` with `defer_until = now + NR_WORKER_DEFER_SECONDS` (300 s).
- Any unexpected error around an `auto_submit` payout is treated as `unknown`:
  critical notification, occurrence consumed, no retry.
- `reconcile_unknown()` lists `status=unknown` payouts for every payer in the
  schedule file and notifies once per payout. The worker has no submit call.

## Notifications

Every event is logged as `worker.event {json}` and POSTed to
`NR_WEBHOOK_URL` when set. Delivery failures are logged and swallowed — they
never stop a payout. Event types: `payout.submitted`, `payout.built`,
`payout.approval_required`, `payout.held`, `payout.unknown`, `payout.failed`,
`schedule.deferred`, `schedule.uncertain`, `schedule.planned`, `worker.error`.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `NR_API_URL` | `http://127.0.0.1:8790` | API base URL |
| `NR_CHAIN_URL` | `http://127.0.0.1:8791` | chain adapter (health/receipt checks) |
| `NR_WORKER_STATE` | `backend/worker/var/state.json` | schedule/run state |
| `NR_WORKER_PAYER` | derived from `NR_TEST_PAYER_KEYPAIR` | default payer |
| `NR_WORKER_AUTO_SUBMIT` | `0` | master switch for `auto_submit` |
| `NR_WORKER_DEFER_SECONDS` | `300` | retry delay after a retryable failure |
| `NR_WORKER_MAX_PER_RUN` | `50` | safety cap on payouts per pass |
| `NR_WEBHOOK_URL` | unset | optional event sink |
| `NR_DEV_MODE` | `1` | send `X-Dev-Payer` instead of a bearer token |

## Tests

```bash
python -m pytest backend/tests/worker -q
```

Fakes for store/desk/chain live in `backend/tests/worker/support.py`; the HTTP
adapter is tested with `httpx.MockTransport`.

# `backend/agent` — autonomous payout agent (B13)

The agent is the part that acts without a human in the loop **inside the
existing guard**. It asks an OpenAI-compatible model to choose exactly one of
two actions, checks that choice against the payer's signed rule, and either pays
through the vault-mode desk or records a reason it did not.

It is not a wallet. It has no keypair, no seed phrase and no arbitrary
destination argument.

## Model decision surface

The model receives **exactly two tools**, both with the same reason-only schema:

```json
{"type":"object","properties":{"reason":{"type":"string"}},"required":["reason"]}
```

| Tool | Meaning |
|---|---|
| `pay_vault` | Pay the payee and amount already pinned in the prompt facts. |
| `hold` | Do not pay; record why. |

The full fact set is in the prompt: payer, payee, amount, rate, rule caps,
allowlist, approval threshold, rule expiry and the allowed actions. The model
cannot look facts up or choose a different payee, amount or destination.

## Internal handlers

These remain available to direct/operator/test callers via
`tools.execute(...)`, but are **not** sent to the model:

| Handler | Effect |
|---|---|
| `get_rate` | Read `GET /v1/rate`; fall back to the desk's own rate. Never invents one. |
| `get_rule` | Read the payer's latest signed rule. Missing rule = refuse. |
| `list_payees` | Read the payer's saved payees. |
| `quote` | Firm desk quote for one saved payee and amount (read-only). |
| `pay_vault` | Quote, policy-check, `DeskService.build(..., mode="vault")`, then `submit(..., mode="vault")`. The agent key signs server-side; **the payer does not sign**. |
| `hold` | Record a reason code and detail. No quote, no build, no submit. |
| `receipt` | Look up a stored receipt by receipt id, payout id or txid. |

Any tool name outside the decision pair is rejected before dispatch during a
model run, and any extra argument (for example `recipient`, `destination`,
`wallet`) is rejected too.

## What it cannot do

- No raw wallet, no signing, no key material. The transaction is built and
  signed by the chain adapter (`backend/chain`) in vault mode.
- No arbitrary destination: the recipient is always the stored payee wallet.
  `pay_vault` has no destination argument.
- No payer signature path: `build`/`submit` are always called with
  `mode="vault"`, and a built transaction with `payer_required: true` is
  refused.
- No retry of an `unknown` outcome. The agent records it and stops; a later run
  for the same payee **and amount** is blocked with `UNKNOWN_OUTCOME_PENDING`.
- No more than one payout action per run.
- No invented model answer. Missing key/model/base URL raises
  `MODEL_NOT_CONFIGURED` before any HTTP request; `MALFORMED_FUNCTION_CALL`,
  a plain-text answer (`MODEL_NO_TOOL_CALL`), invalid JSON arguments or an
  invalid tool become a typed hold.
- No prompt-injection path to a new destination or amount: the run pins the
  payee and amount, `pay_vault` accepts no destination argument, and a mismatch
  is rejected (`PAYEE_MISMATCH` / `AMOUNT_MISMATCH`).
- No mainnet.

## The guard still enforces the caps

The agent's policy (`policy.py`) is a **pre-check**, not a replacement:

```
on-chain mandate guard  (final authority)
        ▲
DeskService vault build/submit  (server-side agent + desk keys)
        ▲
agent policy: rule active / payee allowlisted / amount > 0 /
min(rule, platform) per-payout and weekly caps / rate >= minimum /
approval threshold -> hold / one payout per run / unknown never retried
        ▲
model chooses one of two decision tools
```

Even if the model or the policy is wrong, the on-chain mandate still fails
closed on its own spend caps, allowlist, rate floor and expiry. The policy
mirrors `backend/api/services.py` (same integer math, same cap semantics) so
the agent and the API agree before the chain is reached.

Effective caps are always `min(rule cap, platform ceiling)`:

- per payout: `min(rule.per_payout_cap_usdc, NR_MAX_PAYOUT_USDC)`
- per week: `min(rule.weekly_cap_usdc, NR_WEEKLY_CAP_USDC)`

Weekly spend is read from the API database's payout ledger. Successful agent
payouts and unknown outcomes are written back to that ledger (best effort) so
the next run sees them.

## Environment

Model (OpenAI-compatible, e.g. Gemini's compatibility endpoint):

| Variable | Default | Purpose |
|---|---|---|
| `MODEL_PROVIDER` | `openai-compatible` | Informational provider name |
| `MODEL_API_BASE_URL` | — | API base; `/chat/completions` is appended |
| `MODEL_API_KEY` | — | Bearer token; never printed or journalled |
| `MODEL_NAME` | — | Model identifier |
| `MODEL_MAX_OUTPUT_TOKENS` | `400` | Response cap |
| `MODEL_TIMEOUT_S` | `20` | Timeout **per attempt** |
| `MODEL_MAX_RETRIES` | `3` | Retries for 5xx (and the cap for short 429s); `0` disables |
| `MODEL_RETRY_BACKOFF_S` | `0.5` | Base backoff: 0.5, 1, 2 s per retry |

A missing base URL, key or model raises `MODEL_NOT_CONFIGURED` before any
network call, with no retries.

Quota safety:

- A 429 whose message contains `quota`, `daily` or `retry in` is a daily/free-tier
  quota exhaustion. The client raises `MODEL_QUOTA` immediately with
  `{status: 429, retry_after_s, message}` and **does not retry**, preserving the
  remaining daily quota.
- A 429 with no quota text and a small or absent `Retry-After` is treated as a
  short rate limit. It is retried, but capped at 2 retries (3 attempts total,
  and never above `MODEL_MAX_RETRIES`). A `Retry-After` above 60 s is not retried.
- 5xx keeps the normal `MODEL_MAX_RETRIES` / exponential-backoff behavior.
- Persistent failures raise `MODEL_ERROR` with `{status, attempts, statuses}`.
- Other 4xx, timeouts and transport errors are not retried.

Everything is bounded and fail-closed: the agent holds rather than inventing a
tool call. The Gemini free tier's 20 requests/day quota is the reason for this
split; a quota 429 is an operator action, not a transient blip.

Agent/runtime:

```sh
NR_DB=backend/var/nairarail.db
NR_API_URL=http://127.0.0.1:8790   # used for GET /v1/rate
NR_AGENT_JOURNAL=backend/var/agent/journal.jsonl   # optional
```

Vault mode is configured on the **chain adapter**, not here:

```sh
NR_AGENT_MODE=vault
NR_MANDATE=...
NR_AGENT_KEYPAIR=...
NR_VAULT_TOKEN=...
NR_TRACKER=...
NR_ATTESTATION=...
NR_OWNER=...
# optional, otherwise read on chain:
NR_MANDATE_POLICY_VERSION=...
```

`backend.agent` never reads `NR_AGENT_KEYPAIR` and never opens a keypair file.

## Run

```sh
# one explicit payout, 0.1 USDC to a saved payee
python -m backend.agent --once \
  --payer <owner_wallet> \
  --payee <payee_id> \
  --amount-usdc 0.1

# process at most one due worker schedule (the worker's state file is used)
python -m backend.agent --due

# only this payer's due schedules
python -m backend.agent --due --payer <owner_wallet>
```

Useful overrides: `--db`, `--journal`, `--now <epoch>`.

The command prints one JSON object. Exit codes: `0` paid/observed, `1`
held/unknown/error, `2` usage/config. A hold is a successful safety outcome,
not a crash.

`--due` claims the occurrence in the worker state before anything can move
money (`begin_run`). A model outage defers instead of consuming the occurrence;
a paid/held/unknown outcome closes and advances it. It processes **at most one**
schedule per invocation.

## Journal

`backend/var/agent/journal.jsonl`, one JSON object per run:

```json
{"v":1,"ts":"2026-11-28T12:00:00+00:00","run_id":"…","payer":"…",
 "payee_id":"payee_…","amount_in_usdc":100000,"mode":"vault",
 "tool":"pay_vault","action":"paid","ok":true,"reason":"OK",
 "txid":"…","model":"gemini-3.8-flash","quote":{"rate_micro":1400000000,…}}
```

It is append-only, fsynced, and the journal directory gets its own `.gitignore`
at runtime so decisions are never committed. A journal write failure is reported
in the result (`journal_error`) but never turns a sent payment into a retry.

Reasons you will see include: `RULE_MISSING`, `RULE_EXPIRED`,
`PAYEE_NOT_ALLOWED`, `OVER_CAP`, `RATE_TOO_LOW`, `APPROVAL_REQUIRED`,
`MODEL_NOT_CONFIGURED`, `MODEL_QUOTA`, `TOOL_NOT_ALLOWED`, `TOOL_INVALID_ARGUMENT`,
`UNKNOWN_OUTCOME`, `UNKNOWN_OUTCOME_PENDING`, `ONE_PAYOUT_PER_RUN`.

## Tests

```sh
python -m pytest backend/tests/agent -q
```

The suite uses a fake model and a fake desk/chain. It never sends a devnet
transaction. It covers:

- the decision request contains exactly `pay_vault` and `hold`, each with the
  `{reason: string}` schema, and the prompt carries the full facts;
- model chooses `pay_vault` within the rule → vault build + submit with a fake
  txid, settled ledger row and receipt;
- over-cap (rule and platform), weekly cap, unknown payee, payee off the signed
  allowlist, payee not allowlisted, low rate, approval threshold → hold with no
  build/submit;
- invalid tool, arbitrary destination argument, missing model key,
  `MODEL_QUOTA`, `MALFORMED_FUNCTION_CALL` and `MODEL_NO_TOOL_CALL` → typed hold;
- unknown outcome is written as `unknown` and a second run is blocked;
- one payout action per run;
- `--due` processes at most one schedule;
- journal is append-only JSONL.

Live devnet test (opt-in, no mainnet):

```sh
NR_E2E=1 \
NR_E2E_PAYER=<owner_wallet> \
NR_E2E_PAYEE=<payee_id> \
NR_E2E_AMOUNT_USDC=0.1 \
python -m pytest backend/tests/agent/test_live.py -q
```

This requires the chain adapter in vault mode with a funded mandate vault, the
desk USDC ATA and the recipient cNGN ATA already created.

## Blockers / operating notes

- **Vault must be funded and configured.** `pay_vault` needs
  `NR_MANDATE`, `NR_AGENT_KEYPAIR`, `NR_OWNER`, `NR_VAULT_TOKEN`, `NR_TRACKER`,
  `NR_ATTESTATION` and the chain adapter running with `NR_AGENT_MODE=vault`.
  Without them the desk returns `VAULT_NOT_CONFIGURED` and the agent holds.
- **Recipient and desk token accounts must exist.** Vault mode cannot create
  ATAs inside the fill transaction (envelope size). The recipient cNGN ATA and
  desk USDC ATA must be created first.
- **Model tool calling must be supported.** A model that answers in prose
  instead of calling a function produces `MODEL_NO_TOOL_CALL` and a hold, never
  a guessed payment.
- **Free-tier quota.** A quota/daily 429 is surfaced as `MODEL_QUOTA` and is not
  retried. Wait for the provider's `retry_after_s` (or raise the quota) before
  running again.
- **The agent writes settlement rows** to the API SQLite ledger so the weekly
  cap accounts for autonomous payments. If that write fails it is journalled as
  a note; the on-chain guard is still the backstop.
- **No mainnet path exists in this build.**

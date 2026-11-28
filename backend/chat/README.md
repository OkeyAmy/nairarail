# `backend.chat` — conversational agent

The payer-facing chat for NairaRail. It turns a sentence into **one action
card**; it never quotes, pays, creates a rule or changes state. The browser,
Telegram bot or console confirms the card through the existing money endpoints.

```
backend/chat/
├── __init__.py     exports install(), router, ChatService
├── store.py        chat_messages table in NR_DB
├── prompts.py      compact facts + strict JSON instruction
├── service.py      deterministic commands, model call, action validation
└── router.py       POST /v1/chat and GET /v1/chat/history
```

Tests live in `backend/tests/chat/` and use a fake model plus a temp SQLite
database. **No test calls a live model.**

## Mount

```python
from backend.chat import install

install(app)                    # idempotent
# or, with an injected model for a test / harness:
install(app, llm=my_fake_llm)
```

`install` attaches the router once, stores the service on
`app.state.chat_service`, and creates `ChatMessageStore(config.db)` unless a
`chat_store` is supplied. It requires the host app to expose the usual
`app.state.config`, `app.state.store` and (optionally) `app.state.desk` that
`backend.api.app.create_app` already sets. The orchestrator mounts it from
`backend/server.py`; nothing under `backend/api` is edited.

## Endpoints

### `POST /v1/chat`

Authenticated with `backend.api.deps.get_payer` — SIWS bearer token, bot service
headers (`X-Bot-Token` + `X-Telegram-User` + `X-Payer`), or the local dev
`X-Dev-Payer` header.

```json
{ "message": "pay Ada 0.1", "conversation_id": "conv_..." }
```

`conversation_id` is optional; omit it on the first turn and reuse the returned
id. If a supplied id already belongs to another payer the request is
`404 NOT_FOUND` rather than merging transcripts.

Success:

```json
{
  "ok": true,
  "conversation_id": "conv_ab12...",
  "reply": "Ada — 0.1 USDC is ready as a quote card. Review and confirm in the app; nothing has moved.",
  "action": {
    "type": "quote",
    "payee_id": "payee_...",
    "amount_usdc": "0.1",
    "expires_at": null
  },
  "model": "gemini-..."
}
```

`action` is `null` when the turn is only conversation or the request cannot be
turned into a safe card.

Action types:

| type | fields | the client then calls |
|---|---|---|
| `quote` | `payee_id`, `amount_usdc` | `POST /v1/quotes` |
| `pay` | `payee_id`, `amount_usdc` | `POST /v1/quotes` → `POST /v1/payouts` |
| `set_rules` | `per_payout_cap_usdc`, `weekly_cap_usdc`, optional `min_rate_micro`, `approval_threshold_usdc` | `POST /v1/rules` after consent |
| `pause` | — | the rules/schedule API |
| `resume` | — | the rules/schedule API |

`set_rules` is only a **proposal**. It contains only numbers present in the
user's message. If the user did not state both caps, the reply asks for the
missing one and `action` is `null`. There are no default caps and no `5/20`.

### `GET /v1/chat/history?conversation_id=conv_...&limit=50`

Authenticated. Returns only the caller's own messages, oldest first:

```json
{ "ok": true, "conversation_id": "conv_...",
  "messages": [
    {"role": "user", "content": "pay Ada 0.1", "action": null, "created_at": "..."},
    {"role": "assistant", "content": "...", "action": {"type": "quote", "...": "..."}, "created_at": "..."}
  ] }
```

An unknown id, or one owned by another payer, returns `messages: []` — it never
confirms that another payer's conversation exists.

## Deterministic commands

These never call a model and are answered from the store/desk:

| command | source |
|---|---|
| `rate` | `desk.state()` through `api.services.get_desk_state`; no invented fallback rate |
| `rules` | the payer's latest signed rule, or "none signed yet" |
| `payees` | the payer's saved payees (wallets truncated) |
| `receipts` | the payer's last five payouts and txids |
| `help` | capabilities and the no-money-moved boundary |

They start with the command word (`/rate`, `rate?`) and simple lead-ins are
understood (`what's the rate`, `show my payees`, `tell me the rules`).

## Model call

Everything else goes to an OpenAI-compatible chat-completions endpoint using
`backend.agent.llm.ModelConfig` (same env vars: `MODEL_API_BASE_URL`,
`MODEL_API_KEY`, `MODEL_NAME`, plus the usual timeout/retry knobs) with:

```json
{ "response_format": {"type": "json_object"}, "temperature": 0.0 }
```

The model sees a compact fact sheet only: payer wallet, desk rate, the signed
rule, saved payee ids/names/truncated wallets, and the last few payouts. It
never sees a key, and the prompt says it cannot name a new destination. The last
8 messages of the conversation are included.

The service then re-validates the returned JSON:

* unknown top-level fields, unknown action types and unknown action fields fail
  closed;
* `payee_id` must resolve to one of the payer's saved payees (exact id, exact
  name, or a unique name prefix);
* the payee must be allowlisted and, when the rule has a signed allowlist, on
  that list;
* `amount_usdc` must be a positive decimal with at most six decimals and must
  pass the existing `check_caps` helper (per-payout and weekly cap);
* `set_rules` numbers must literally appear in the user's message (including
  `min_rate_micro` expressed as NGN per USD);
* `pause`/`resume` are cards only — no state is touched.

## Failures

| situation | response |
|---|---|
| model missing, quota (429), 5xx, timeout, invalid JSON, schema violation | `503`, `{ok:false, code:"MODEL_UNAVAILABLE", reply: <safe fallback>, action:null, model:null, conversation_id}` |
| unknown payee / bad amount / over cap / not allowlisted / missing cap | `200`, `ok:true`, `action:null`, a short question in `reply` |
| bad `conversation_id` | `400 VALIDATION` |
| another payer's conversation id | `404 NOT_FOUND` |
| no auth | `401 AUTH` (from `get_payer`) |

The user and assistant turns are persisted in both success and model-failure
paths, so history remains readable when the model is down. A model failure never
invents an action.

## Storage

```sql
CREATE TABLE chat_messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    payer           TEXT NOT NULL,
    role            TEXT NOT NULL,      -- 'user' | 'assistant'
    content         TEXT NOT NULL,
    action_json     TEXT,               -- JSON object or NULL
    created_at      TEXT NOT NULL
);
```

The table is created idempotently in `NR_DB` (the same file the rest of the
backend uses) with its own connection, the same pattern as
`backend/link/store.py`. It never touches the money tables except reads.

## Tests

```bash
python -m pytest backend/tests/chat -q
```

Coverage: deterministic commands, the quote/pay card with no payout, the
`set_rules` proposal with no rule created, missing/unstated caps, unknown payee,
bad amounts, over-cap, signed allowlist, pause/resume cards, model-unavailable
fallback, schema violations, history/payer scoping, auth, the HTTP shape,
`install` idempotency, and the model client's JSON mode/retry/redaction against
`httpx.MockTransport`.

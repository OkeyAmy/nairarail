# NairaRail web app (`backend/webapp`)

The payer-facing product: a landing page and a mobile-first SPA that signs a
login message with the payer's wallet, then signs each payout. No build step, no
bundler, no npm install. FastAPI serves the HTML and two static files; the API
stays exactly where it is.

This is the NairaRail product surface, not the old Mandate app.

## Routes

| Method | Path | What it does |
|---|---|---|
| GET | `/` | Landing page. Product line, public rate, receipt lookup, CTA to `/app`. Replaces the API's JSON root. |
| GET | `/app` | SPA shell. |
| GET | `/app/{path:path}` | Same shell for deep links (`/app/send/quote`, `/app/settings`, …). |
| GET | `/app/static/app.js` | The SPA (vanilla JS, hash routing). |
| GET | `/app/static/app.css` | The stylesheet. |
| GET | `/app/config.json` | Non-secret browser config: cluster, RPC, mints, desk address, caps, version. No payer address, no key path, no credential. |
| GET | `/app/static/{anything-else}` | 404. Only the two named assets are served. |

Screens (hash routes inside `/app`):

```
#/                 home: balances, rate, payees, recent payouts
#/send             select/add payee, amount USDC
#/send/quote       firm quote: rate, effective rate, out, min-out, countdown
#/send/sign        waiting for the wallet signature
#/send/done        receipt card + link to /r/<id>
#/send/failed      typed code, "No money moved.", retry paths
#/activity         every payout, each row links to its receipt
#/activity/<id>    one payout
#/payees           saved payees
#/payees/new       add a person
#/rules            your limits: caps, min rate, approval, allowlist, expiry
#/agent            chat with the assistant; action cards need confirmation
#/settings         linked wallet, network, sign out, links
```

## How to mount

The orchestrator owns `backend/server.py`. Call `install(app)` **after** the API
app is created (so the landing can replace the API's JSON `/`). It is idempotent.

```python
from backend.webapp import install

app = create_app(...)      # backend.api.app
install(app)               # landing + /app + assets
```

`install` removes any existing top-level `GET /`, mounts this router, and moves
its routes to the front of the routing table. The API's `/v1/*`, `/health`,
`/docs`, `/r/{id}` and `/console` routes are untouched. Tests in
`backend/tests/webapp/test_webapp.py` assert both the landing override and that
`/health` + `/v1/config` still answer on the composed app.

If you mount only the router (`app.include_router(router)`), the API's JSON `/`
will win because Starlette resolves the first-declared route. Use `install`.

## Authentication: message signature, not an address

The browser never identifies a payer by typing an address and never sends a
development identity header. Login is proof of wallet ownership:

1. `POST /v1/auth/nonce {wallet}` returns `{nonce, message, expires_at}`.
2. The SPA calls the wallet's `signMessage(new TextEncoder().encode(message),
   "utf8")` — Phantom, Solflare, or another injected Solana wallet.
3. The 64-byte signature is base58-encoded in the browser and sent to
   `POST /v1/auth/verify {wallet, signature, nonce}`.
4. The API returns `{token, payer}`. The SPA stores the token in
   `sessionStorage` for this tab and sends
   `Authorization: Bearer <token>` on every protected `/v1` call. The public
   rate endpoint and the auth challenge/verify calls deliberately omit it.
5. **Sign out** removes the token and payer from session storage and disconnects
   the wallet. A `401` clears the session and returns to the sign-in card.

The login message is not a transaction: no fee, no signature over a transfer,
and no money moves. The token is never placed in a URL, rendered in the DOM, or
logged. It lives in memory plus this tab's `sessionStorage`; a new tab signs in
again. There is no long-lived local storage of credentials.

The API's development identity header is not used anywhere in this web app. Its
server-side payer auto-submit path is not exposed in the browser and there is no
"test payer" button; the only payout path is the connected wallet signing the
transaction. A developer who wants the server-side harness can use the console
or the API directly.

## The payout flow

1. **Quote** — `POST /v1/quotes` with integer USDC base units (6 decimals).
   The card shows the desk rate, the effective rate after spread, fee, amount
   out, minimum out, desk and a live countdown.
2. **Build** — `POST /v1/payouts {quote_id}` returns the payout and an
   `unsigned_tx` (base64). The desk is a required co-signer, so the transaction
   is **partially signed**: the payer signs, the desk signs, then the chain
   executes both legs atomically.
3. **Wallet signature** — `@solana/web3.js@1.99.0` is loaded from unpkg with a
   pinned version and a SHA-384 integrity hash. The browser deserializes with
   `Transaction.from`, calls the wallet's `signTransaction`, then serializes
   with `requireAllSignatures: false` / `verifySignatures: false`.
4. **Submit** — `POST /v1/payouts/{id}/submit {signed_tx}` with the bearer token.
   The response carries the settled payout and receipt; the UI links to
   `/r/<receipt_id>`.

### Partial-signing caveat

Some wallet versions refuse to sign a transaction that still has an empty
required-signature slot (the desk's). That is a wallet limitation. When it
happens the app shows `WALLET_PARTIAL_SIGN`, the wallet's reason, and
**“No money moved.”** It does **not** fall back to a server key and does not
submit anything. The user can retry the signature, start over with a fresh
quote, or try a wallet that supports partial signing.

A wallet preflight runs before `POST /v1/payouts`; a wrong network or a changed
account fails before the quote is consumed or a transaction is built.

## Network check

After sign-in the browser calls `getGenesisHash` on the RPC in
`/app/config.json` and compares it with the Solana devnet genesis hash. A
mainnet wallet is labelled **wrong network** and payout signing is blocked;
reading and quoting still work. The check is best-effort: an unavailable RPC is
labelled **network unchecked**, and the chain is still the final authority.

## Environment

The web app reads no environment of its own. It uses the API config:

| Variable | Effect on the browser |
|---|---|
| `NR_RPC` | The browser reads this from `/app/config.json` for the devnet genesis check and is added to the CSP `connect-src`. |
| `NR_API_URL` | Not used by the browser. The SPA always calls same-origin `/v1/...`. |
| `NR_CLUSTER` | Must stay `devnet`. There is no mainnet path in this build. |

## Rates: one public source

The landing page and the home rate card read **`GET /v1/rate`**. It requires no
wallet and no bearer token. The app accepts either the flat rate object or a
`{rate: {...}}` envelope and reads:

- `rate_micro` — integer micro NGN per USD;
- `source` — the feed that produced it;
- `at` / `at_iso` — when it was observed;
- `expires_at` — the end of its validity window;
- `stale` — whether it is the last good observation.

The card shows the source, observation time and a **fresh** or **stale** badge.
A past `expires_at` is also treated as stale. The landing strip shows the same
status.

`RATE_UNAVAILABLE` (or any other failure) renders a **rate unavailable** state
with the typed code and a retry action. The app never substitutes a configured
rate and never shows the 1,400 dev value as if it were live. `/app/config.json`
carries no rate field; if the app falls back to `/v1/config` for cluster, mints,
caps or version, it deletes that response's rate fields before storing it. No
code path turns a config value into a displayed rate.

The wallet-authenticated `GET /v1/desk/state` is not used for the rate card.
Quote screens use the firm quote returned by `POST /v1/quotes`, which is the
number a payout actually settles at.

## Rules are user-defined

`/app#/rules` fetches `GET /v1/rules`. If the payer has no rule, it renders an
**empty** form; it never pre-fills the configured 5/20 USDC values. The form
asks for:

- per-payout cap (USDC, required);
- weekly cap (USDC, required);
- minimum rate (NGN per USDC, optional);
- approval threshold (USDC, optional);
- payee allowlist (checkboxes over saved payees, optional);
- expiry (`datetime-local`, optional).

Submitting sends `POST /v1/rules` with exactly those values
(`per_payout_cap_usdc`, `weekly_cap_usdc`, `min_rate_micro`,
`approval_threshold_usdc`, `payee_allowlist`, `expires_at`) and displays the
rule returned by the API. `VALIDATION` is shown with its message; a per-payout
cap above the weekly cap is caught before the request.

Platform caps are labelled **platform maximum** and described as a service
ceiling, not the payer's rule. The rules card shows only the user's values.

If a quote or payout call returns `RULES_REQUIRED`, the SPA routes to the rules
form with the typed code and message. Saving a rule clears the prompt; the
payer can return to send and quote again.

## Conversational agent

`#/agent` (also linked from Home and Settings) is a plain chat. It sends
`POST /v1/chat {message, conversation_id?}` with the same SIWS bearer token as
every other protected call and renders `reply` as chat. It never sends a
development identity header.

The response's `action` decides the card:

- `quote` / `pay` — **Get quote** calls `POST /v1/quotes` with the proposed
  `payee_id` and amount, then hands off to the existing `#/send/quote` card and
  wallet sign/submit flow. The chat itself creates no quote.
- `set_rules` — the proposed caps, minimum rate, approval threshold and expiry
  appear as editable fields. They are pre-filled only from the action, never
  from config or a 5/20 default. **Confirm rules** sends `POST /v1/rules`;
  **Cancel** sends nothing. Nothing is saved on receipt of the reply.
- `pause` / `resume` — a confirm button calls the rules API
  (`POST /v1/rules/pause` or `/v1/rules/resume`). If a build has no such route,
  the card shows `RULES_UNAVAILABLE` and no money moved.

Deterministic answers and `action: null` remain plain chat. A
`MODEL_UNAVAILABLE` failure (or any other typed failure) is shown as a chat
message with **“No money moved.”**; no action card is invented.

## Errors and expiry

- Every API failure is parsed as `{ok:false, code, message, detail}` and shown
  with the typed code and **“No money moved.”** The one exception is
  `UNKNOWN_OUTCOME`: the UI says “Do not retry” instead, because money may have
  moved and the transaction id must be checked first.
- Quote expiry is a visible countdown. At zero the action buttons disable, the
  card says “Rate expired. No money moved.”, and **Refresh quote** requests a new
  firm quote.
- A held payout (approval threshold) is shown as held, without a receipt, and
  without a retry.
- A `401` clears the session and returns to sign-in.

## Security notes

- No secret is in the browser. The SPA only receives a bearer token, public
  addresses, quote numbers, unsigned transactions and receipts.
- `/app/config.json` returns no payer address, key bytes, key path or credential.
- Only two static files are served; `/app/static/../router.py` and friends 404.
- All API-supplied strings are rendered with `textContent`; hrefs are built with
  `encodeURIComponent`. The only reflected server value (the initial route path)
  is HTML-escaped into a `<meta>` tag.
- CSP: same-origin scripts/styles, unpkg + jsdelivr for the pinned Solana
  library, the configured RPC for `connect-src`, no frames, no objects, no
  inline script or style.
- The token is held in `sessionStorage`, not local storage, and is cleared by
  Sign out or a `401`.
- The app is devnet-only and labels test funds everywhere.

## Tests

```bash
python -m pytest backend/tests/webapp -q
```

Covered: the landing replacing the API root, deep-link shell, both static
assets, endpoint names in the JS, the signature-login calls and bearer header,
absence of the development header and server-side demo, `sessionStorage` token
handling, absence of key material, the public `/v1/rate` source with no config
fallback, no hardcoded fake rate, security headers, route escaping, traversal
404s, unknown routes, idempotent install, that the real API routes still work
after mounting, a live API test that signs a nonce and uses the issued bearer
token, empty rules-form fields with no config defaults, a rules POST with the
user's values, `VALIDATION` explanation, and `RULES_REQUIRED` routing to the
rules form. The agent tests assert the `/v1/chat` call and conversation id, the
three action cards, the confirmation gate before `/v1/rules`, the quote handoff
to the existing sign flow, no config/default caps in a rules proposal, and no
development header in the chat code.

## Not built here

No payday batch UI, no claim page, no rule-signing consent sheet, and no bank
redemption. The API and `/r/{id}` receipt page own those boundaries; this app
links to them rather than faking them.

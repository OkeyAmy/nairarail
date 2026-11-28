# Backend build — agents and layers

Five agents, five disjoint directories. Shared contract: [`INTERFACE.md`](INTERFACE.md).

| Agent | Layer | Owns | Depends on |
|---|---|---|---|
| **B1** | Domain, SQLite, auth, API | `backend/config.py`, `backend/core/`, `backend/api/`, `backend/tests/core/`, `backend/tests/api/`, `backend/requirements.txt` | — |
| **B2** | Solana chain adapter + desk | `backend/chain/`, `backend/desk/`, `backend/tests/chain/`, `backend/tests/desk/` | `@solana/web3.js`, devnet mints |
| **B3** | Worker, schedules, e2e | `backend/worker/`, `backend/scripts/`, `backend/tests/worker/`, `backend/tests/e2e/` | B1, B2 |
| **B4** | SPL vault guard | `programs/mandate/src/`, `programs/mandate/client/`, `programs/mandate/tests/spl/`, `backend/tests/guard/` | Rust, local validator |
| **B5** | Receipt page, console, metrics | `backend/public/`, `backend/console/`, `backend/tests/public/` | B1 |
| **B6** | Telegram bot | `backend/telegram/`, `backend/tests/telegram/` | B1, B7 |
| **B7** | Rates, redemption adapter, events, notifications | `backend/integrations/`, `backend/tests/integrations/` | B1 |
| **B8** | Admin, rate limit, idempotency, audit, deploy | `backend/admin/`, `backend/ops/`, `backend/server.py`, `deploy/`, `backend/tests/admin/`, `backend/tests/ops/` | B1, B2 |

## Layers

1. **Config** — cluster, mints, keys, limits.
2. **Domain** — payee, quote, payout, batch, receipt, rule, state machines.
3. **Store** — SQLite repositories and migrations.
4. **Auth** — nonce, Ed25519 verify, bearer token, dev mode.
5. **Chain** — build/submit the atomic USDC + cNGN fill, memo, balances.
6. **Desk** — rate, spread, inventory, quote, fill, P&L.
7. **API** — FastAPI routes, validation, error model.
8. **Worker** — schedules, quote refresh, held/unknown handling.
9. **Public** — receipt verification, statement, metrics.
10. **Guard** — SPL vault and on-chain caps.
11. **Console** — a thin HTML page to exercise the API, not a product UI.
12. **E2E** — one devnet payout through every layer.
13. **Telegram** — the same product in chat: rate, pay, payday, status, rules.
14. **Integrations** — rate source, redemption adapter, events, notifications.
15. **Ops** — admin, rate limit, idempotency, audit, Docker, compose.

## Rules for every agent

- Work only in your directory. Never edit another agent's files.
- Do not `git commit`, `git push`, or touch `/tmp/mandate-private`.
- Devnet only. No mainnet transactions.
- Do not print or commit secrets. Keys are paths from env.
- Tests must run without a browser. Use the test keypairs when a devnet send is
  required, and keep amounts tiny.
- Return: what you built, how to run it, tests, and blockers.

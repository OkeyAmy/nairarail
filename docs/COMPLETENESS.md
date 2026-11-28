# Completeness contract

“Complete” means every layer below has **code + tests + a live devnet run**, and
every page/command in `docs/PAGES.md` either works or is explicitly marked
**coming soon** with a reason. It does not mean mainnet or real money.

## Acceptance criteria

1. `python -m pytest backend/tests -q` → **0 failed**.
2. `node --test backend/tests/guard/client-abi.test.mjs` → pass.
3. `python backend/scripts/e2e.py` → **PASS** with a live rate.
4. `evidence/verify-stack/autonomous-fill.mjs` → settled vault spend, both legs.
5. `/`, `/app`, `/app/send`, `/link`, `/console`, `/r/<id>` → 200 and a real
   payout can be completed from the web.
6. Telegram: `/start`, `/connect`, `/rate`, `/pay`, `/payday`, `/status`,
   `/receipt`, `/rules` work with a linked wallet.
7. `docker compose -f deploy/docker-compose.yml config` → valid.
8. No `.env`, keypair, or token in git.
9. README, PRODUCT, PAGES, ARCHITECTURE, PROOF and RENAME match the code.

## Layer matrix

| # | Layer | Owner | State | Proof |
|---|---|---|---|---|
| 1 | Config, domain, store, auth | B1 | **done** | 102 tests; strict auth |
| 2 | API, validation, errors | B1 | **done** | 72+ tests; live |
| 3 | Chain adapter, payer fill | B2 | **done** | e2e + live tx |
| 4 | Desk, quotes, inventory | B2 | **done** | 152 tests; live rate |
| 5 | Worker, schedules, held/unknown | B3 | **done** | 103 tests |
| 6 | SPL vault guard | B4 | **done** | 36 SPL + 82 native |
| 7 | Receipts, metrics, console | B5 | **done** | 28 tests |
| 8 | Telegram base | B6 | **done** | 96 tests |
| 9 | Rates, redemption adapter, events | B7 | **done** | 95 tests |
| 10 | Admin, rate limit, idempotency, deploy | B8 | **done** | 33 tests |
| 11 | Wallet link from web | B9 | **done** | 49 tests; live `/link` |
| 12 | Telegram completeness | B10 | **done** | 159 tests; `/link` removed |
| 13 | Vault mode in backend | B11 | **done** | devnet autonomous tx |
| 14 | Web app (SPA) | B12 | **done** | 19 tests; SIWS; live |
| 15 | Integration + full suite | orchestrator | **done** | 959 passed, 3 skipped |
| 16 | Conversational agent (web + Telegram) | B14/B15 | **done** | 66 chat + 213 web/telegram tests |

## Acceptance run — 2026-11-28

| Check | Result |
|---|---|
| `pytest backend/tests` | **959 passed, 3 skipped** |
| Payer e2e | **PASS** — tx `3NqekXVyHZRwbYQ18dFAh756Lv95UKm2zGJjhPxtQBDeGS4J4mLAWdGkzsRHch7dN3YK9SeFLM4458gnN7WQZHhb` |
| Live rate | 1,428,478,368 → 1,399,908,800; 0.1 USDC → 139.990880 cNGN |
| Autonomous vault e2e | **PASS** — tx `3TDuQ7N1esn5HRoyaAWJVrLRyMR4QShdMYkMTzcYrjHX2QQyryfjveh9Pi2mqLUkZpRe1yQ3vYrCoz8nPWURqD1y` |
| `/`, `/app`, `/app/static/app.js` | 200 |
| `/v1/rate` | 200, live Jupiter source |
| `/link?code=…` | 200 with a valid code |
| `/console` | 404 (dev gate off) |
| `/r/<unknown>` | 404 |
| Telegram tests | 213 with webapp; `/link <wallet>` removed; rules and chat |
| Web tests | 23, SIWS + no `X-Dev-Payer`; chat at `#/agent` |

| Rules | user-defined caps; pause/resume; no config fallback |
| Chat | rate/rules/payees/receipts live; quote/rule/pause cards; model quota returns `MODEL_UNAVAILABLE` |
| Web link, mock Phantom | happy path linked; no-provider deep link; 20 s hang timeout |

Still manual:

- `/connect` with your own phone/Phantom.
- One web payout signed by your wallet.
- Mainnet and cNGN redemption (explicitly out of scope).

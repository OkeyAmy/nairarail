# NairaRail deploy (devnet)

Four containers, one `.env`:

| Service | What it is | Port |
|---|---|---|
| `chaind` | Node 22 chain adapter; co-signs the atomic USDC/cNGN fill | `127.0.0.1:8791` |
| `api` | FastAPI (`uvicorn backend.server:app`) + admin + ops middleware | `8790` |
| `worker` | Scheduled payouts (`python -m backend.worker --interval 60`) | — |
| `telegram` | Bot (`python -m backend.telegram`) — optional | — |

Devnet only. There is no mainnet path in this build.

## Run

```sh
cp deploy/.env.example deploy/.env
# edit deploy/.env: set NR_ADMIN_TOKEN, NR_KEYS_DIR, and the keypair paths
openssl rand -hex 32            # paste into NR_ADMIN_TOKEN=

mkdir -p deploy/secrets
# put desk.json and payer.json in deploy/secrets (never commit them)

make -f deploy/Makefile backend-up
curl -s localhost:8790/health
curl -s -H "X-Admin-Token: $NR_ADMIN_TOKEN" localhost:8790/v1/admin/health
```

The desk keypair is mounted read-only at `/keys/desk.json` in `chaind`. It is
never copied into an image. The chain port is bound to loopback.

`deploy/.env` is git-ignored (the root `.gitignore` ignores `.env` and
`.env.*`, with an explicit exception for `.env.example`). Do not commit it.

## Telegram

The public bot is **https://t.me/NairaRail_bot**.

To run your own, it needs a real token from
[@BotFather](https://t.me/BotFather):

```sh
# deploy/.env
NR_TELEGRAM_BOT_TOKEN=123456:replace-me
NR_TELEGRAM_BOT_USERNAME=NairaRail_bot
```

With `NR_TELEGRAM_BOT_TOKEN` empty, the `telegram` service prints a note and
exits 0; `api`, `chaind` and `worker` keep running. The token is read from the
environment only and is never logged.

## Tests

```sh
make -f deploy/Makefile backend-test   # local pytest, no Docker
make -f deploy/Makefile e2e            # one devnet payout (exits 2 on SKIP)
```

`e2e` needs funded devnet keypairs. A skip is not a pass.

## Notes

- `api` and `worker` share the `api-data` volume for SQLite (`NR_DB=/data/nairarail.db`).
- Admin endpoints require `X-Admin-Token`; with `NR_ADMIN_TOKEN` unset they
  answer a typed `503` rather than allowing access.
- `POST /v1/payouts` honours `Idempotency-Key`; the stored response is replayed
  and a second payout is never created for the same key.
- No secrets belong in `deploy/.env.example`, images, or compose files.

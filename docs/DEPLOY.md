# Deploy — nairarail.okeyamy.xyz

Target: **https://nairarail.okeyamy.xyz** (devnet first; mainnet later).
One origin serves the web app, the API, the link page and the receipts. The
chain adapter and worker stay private.

## 1. DNS

Create the record for the subdomain at the DNS provider for `okeyamy.xyz`:

| Type | Name | Value |
|---|---|---|
| A | `nairarail` | the server IPv4 |
| AAAA | `nairarail` | the server IPv6, if any |

If Cloudflare proxies the record, keep the proxy on and set SSL mode to
**Full (strict)**. Caddy will still obtain a certificate on the origin.

## 2. Services

| Service | Port | Public |
|---|---|---|
| `caddy` | 80, 443 | **yes** — TLS + proxy |
| `api` | 8790 | no — bound to `127.0.0.1`, proxied by Caddy |
| `chaind` | 8791 | no — internal only |
| `worker` | — | no |
| `telegram` | — | outbound long polling |

Only 80/443 are exposed. The desk key and agent key are mounted read-only into
`chaind`; the API never holds them.

## 3. Production env (`deploy/.env`)

```env
NR_CLUSTER=devnet
NR_RPC=https://api.devnet.solana.com
NR_PUBLIC_URL=https://nairarail.okeyamy.xyz
NR_API_URL=http://api:8790
NR_CHAIN_URL=http://chaind:8791
NR_API_BIND=127.0.0.1
NR_CORS_ORIGINS=https://nairarail.okeyamy.xyz
NR_DEV_MODE=0
NR_ALLOW_DEV_AUTH=0
NR_RATE_SOURCE=jupiter
NR_DB=/data/nairarail.db
NR_ADMIN_TOKEN=<random 32 bytes>
NR_BOT_INTERNAL_TOKEN=<random 32 bytes>
NR_TELEGRAM_BOT_TOKEN=<from BotFather>
NR_TELEGRAM_BOT_USERNAME=NairaRail_bot
NR_KEYS_DIR=./secrets
```

Vault mode, when enabled:

```env
NR_AGENT_MODE=vault
NR_MANDATE=<mandate pda>
NR_AGENT_KEYPAIR=/keys/agent.json
NR_OWNER=<owner wallet>
NR_VAULT_TOKEN=<vault token pda>
NR_TRACKER=<tracker pda>
NR_ATTESTATION=<attestation pda>
```

Never commit `deploy/.env`, `deploy/secrets/`, or any keypair.

## 4. Deploy

```bash
cd deploy
cp .env.example .env        # fill the values above
mkdir -p secrets            # desk.json, agent.json, payer.json
docker compose --profile prod up -d --build
docker compose ps
```

Caddy obtains the certificate on first request. Check:

```bash
curl -s https://nairarail.okeyamy.xyz/health
curl -sI https://nairarail.okeyamy.xyz/
```

## 5. Smoke tests

1. `https://nairarail.okeyamy.xyz/` — landing + live rate.
2. `/app` — connect Phantom/Solflare, SIWS, balances.
3. `/console` — **404 in production** (dev harness is disabled).
4. `/link?code=…` — open from the bot on a phone; signing works because the
   origin is HTTPS.
5. Telegram `/connect` → link → `/rate` → `/pay 0.1 Ada`.
6. `/r/<id>` — receipt verifies the memo and both legs.
7. `/v1/admin/health` with `X-Admin-Token` — service status.

## 6. Security checklist

- [ ] `NR_DEV_MODE=0`, `NR_ALLOW_DEV_AUTH=0`
- [ ] `X-Dev-Payer` refused off loopback
- [ ] web uses SIWS bearer tokens, not a typed wallet
- [ ] bot uses `X-Bot-Token` + linked wallet, not a typed wallet
- [ ] `/console` returns 404
- [ ] admin token and bot token are random, not in git
- [ ] desk/agent keypairs are mounted read-only
- [ ] Caddy HSTS, TLS, no `Server` header
- [ ] rate limit and idempotency enabled
- [ ] SQLite volume backed up
- [ ] bot token rotated after any chat exposure

## 7. Data and backups

- `api-data` volume holds `nairarail.db` (payees, payouts, receipts, links).
- `worker-state` holds the scheduler state.
- Back up `api-data` daily; the receipts are also on-chain, so the database is
  convenience, not custody.

## 8. Mainnet, later

Mainnet is a separate profile, not a flag flip:

- audit the guard program;
- a licensed desk/partner for cNGN liquidity and redemption;
- real key management for the desk and agent;
- monitoring and incident response;
- legal review of the payout activity.

Until then the deployment is devnet/test funds and the UI says so.

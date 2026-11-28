# Rename plan

The product is **NairaRail**. The deployment domain fixes the name:
`https://nairarail.okeyamy.xyz`. No further product rename is planned unless you
choose a different name.

## Current names

| Layer | Current | Target |
|---|---|---|
| Product | **NairaRail** | keep (matches the domain) |
| Repo | `mandate-private` | `nairarail` (GitHub rename later) |
| Backend package | `backend` | keep |
| Guard program | `programs/mandate`, id `7Xw…` | keep the on-chain id; the folder may become `programs/guard` later |
| Env prefix | `NR_` | keep |
| Domain | — | `nairarail.okeyamy.xyz` |

## Files removed

| Removed | Why |
|---|---|
| `app/` (old Next.js) | replaced by `backend/webapp` |
| `agent/`, `gateway/`, `intent/`, `platform/`, `tee/` | old Mandate services, not imported |
| `demo/`, `proof/` | old Mandate demos/proofs, not imported |
| `docs/archive/`, `legacy/` | old product code and docs |

Kept because they are used:

- `programs/mandate/` — the deployed guard program; its PDA seeds and program id
  are fixed.
- `backend/linkproxy.py` → `deploy/tools/linkproxy.py` — optional local HTTPS
  tunnel helper.
- `reports/`, `evidence/`, `harness/`, `agents/`, `bin/`, `tests/`, `state/` —
  research and evidence, not imported by the product.

## What is safe to rename now

- User-facing strings: `NairaRail`, `@NairaRail_bot`, page titles, receipts.
- `backend` display names, log `service` fields, console header.
- Docs: README, PRODUCT, PAGES, ARCHITECTURE, DEPLOY, COMPLETENESS.
- Private repo name on GitHub (`gh repo rename`).

## What must not be renamed

- The deployed program id `7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8`.
- On-chain account seeds (`b"mandate"`, `b"vault"`, `b"vault-token"`).
- `NR_*` env keys until a deliberate migration.
- Historical evidence paths.

## Rename checklist (later)

1. Rename the GitHub repo to `nairarail`; update remotes.
2. Update `deploy/` service names and compose project name if desired.
3. Keep `programs/mandate` as the guard folder; its deployed seeds use `mandate`.
4. Re-run `pytest backend/tests` and both e2e runs.
5. Rotate the bot token in BotFather after the rename.

## Bot

Current: `@NairaRail_bot`.
Renaming a bot username is a BotFather action; the token stays the same unless
revoked. Do it after the link flow is stable.


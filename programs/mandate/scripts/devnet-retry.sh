#!/usr/bin/env bash
# Idempotent devnet retry: when the free faucet window opens, fund the payer,
# deploy the program and run the devnet e2e. Spends nothing and does nothing
# once evidence/A2/e2e-devnet.json exists. Safe to schedule (e.g. hourly).
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export PATH="${SOLANA_BIN:-$HOME/.local/share/solana/install/active_release/bin}:$PATH"
URL="${DEVNET_RPC:-https://api.devnet.solana.com}"
PAYER="${DEVNET_KEYPAIR:-$HOME/.config/solana/dev3hack/devnet-owner.json}"
LOG="$REPO/evidence/A2/devnet-retry.log"
mkdir -p "$REPO/evidence/A2"

[[ -f "$REPO/evidence/A2/e2e-devnet.json" ]] && exit 0
echo "$(date -u +%FT%TZ) retry: balance $(solana balance -k "$PAYER" --url "$URL" 2>&1)" >>"$LOG"

BAL=$(solana balance -k "$PAYER" --url "$URL" 2>/dev/null | awk '{print $1}')
if [[ -z "${BAL:-}" || "${BAL%.*}" == "0" ]]; then
  for _ in 1 2 3; do
    solana airdrop 2 -k "$PAYER" --url "$URL" >>"$LOG" 2>&1 && break
    sleep 20
  done
fi
BAL=$(solana balance -k "$PAYER" --url "$URL" 2>/dev/null | awk '{print $1}')
if [[ -z "${BAL:-}" || "${BAL%.*}" == "0" ]]; then
  echo "$(date -u +%FT%TZ) still rate-limited" >>"$LOG"; exit 3
fi

bash "$HERE/scripts/deploy-devnet.sh" >>"$LOG" 2>&1 || exit 1
cd "$HERE/client" && node e2e-devnet.mjs >>"$LOG" 2>&1 || exit 1
echo "$(date -u +%FT%TZ) devnet e2e complete" >>"$LOG"

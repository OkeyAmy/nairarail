#!/usr/bin/env bash
# Deploy the mandate program to devnet (free) with the devnet deploy keypair.
# The keypair is never committed: it lives under ~/.config/solana/dev3hack/.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export PATH="${SOLANA_BIN:-$HOME/.local/share/solana/install/active_release/bin}:$PATH"

KEYPAIR="${MANDATE_DEPLOY_KEYPAIR:-$HOME/.config/solana/dev3hack/mandate-program.json}"
PAYER="${DEVNET_KEYPAIR:-$HOME/.config/solana/dev3hack/devnet-owner.json}"
URL="${DEVNET_RPC:-https://api.devnet.solana.com}"
SO="$HERE/target/deploy/mandate.so"

[[ -f "$SO" ]] || { echo "missing $SO — run 'make build'" >&2; exit 1; }
[[ -f "$KEYPAIR" ]] || { echo "missing program keypair $KEYPAIR" >&2; exit 1; }
[[ -f "$PAYER" ]] || { echo "missing payer $PAYER (solana-keygen new -o $PAYER)" >&2; exit 1; }

echo "program id: $(solana address -k "$KEYPAIR")"
echo "payer:      $(solana address -k "$PAYER")"
solana balance -k "$PAYER" --url "$URL" || true

solana program deploy "$SO" \
  --program-id "$KEYPAIR" \
  --keypair "$PAYER" \
  --url "$URL" \
  --with-compute-unit-price 0 \
  | tee "$REPO/evidence/A2/04-devnet-deploy.txt"

solana program show "$(solana address -k "$KEYPAIR")" --url "$URL" \
  | tee -a "$REPO/evidence/A2/04-devnet-deploy.txt"

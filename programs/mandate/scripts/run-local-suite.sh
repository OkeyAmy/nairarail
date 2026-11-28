#!/usr/bin/env bash
# Boot a local validator with both programs preloaded, run the program test
# suite, then the script-driven e2e. Kills the validator on exit.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export PATH="${SOLANA_BIN:-$HOME/.local/share/solana/install/active_release/bin}:$PATH"

PROGRAM_ID="${MANDATE_PROGRAM_ID:-7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8}"
MOCK_ID="${MOCK_PROGRAM_ID:-3zgF5ThYJG3TaKdMSdDxPW3PEVFbApbRkVMVKbJ7oR2v}"
RPC_PORT="${RPC_PORT:-18899}"
RPC_URL="http://127.0.0.1:${RPC_PORT}"
LEDGER="${LEDGER:-/tmp/mandate-test-ledger}"

MANDATE_SO="$HERE/target/deploy/mandate.so"
MOCK_SO="$HERE/tests/fixtures/mock-route/target/deploy/mock_route.so"

for f in "$MANDATE_SO" "$MOCK_SO"; do
  if [[ ! -f "$f" ]]; then
    echo "missing $f — run 'make build build-mock' first" >&2
    exit 1
  fi
done

pkill -f "solana-test-validator --reset --quiet --ledger ${LEDGER}" 2>/dev/null || true
# Wait for the previous validator to release its ports before rebinding.
for _ in $(seq 1 20); do
  ss -lnt 2>/dev/null | grep -q ":${RPC_PORT} " || break
  sleep 0.5
done
rm -rf "$LEDGER"

echo "== starting solana-test-validator on $RPC_URL =="
solana-test-validator --reset --quiet --ledger "$LEDGER" --rpc-port "$RPC_PORT" \
  --gossip-port 18800 --faucet-port 18897 --faucet-per-request-sol-cap 1000 \
  --faucet-per-time-sol-cap 100000 --dynamic-port-range 18910-18960 \
  --bpf-program "$PROGRAM_ID" "$MANDATE_SO" \
  --bpf-program "$MOCK_ID" "$MOCK_SO" \
  >"${LEDGER}.log" 2>&1 &
VALIDATOR_PID=$!
cleanup() { kill "$VALIDATOR_PID" 2>/dev/null || true; wait "$VALIDATOR_PID" 2>/dev/null || true; }
trap cleanup EXIT

for i in $(seq 1 120); do
  if solana cluster-version --url "$RPC_URL" >/dev/null 2>&1; then break; fi
  if ! kill -0 "$VALIDATOR_PID" 2>/dev/null; then
    echo "validator exited early; log:" >&2; tail -40 "${LEDGER}.log" >&2; exit 1
  fi
  sleep 0.5
done
solana cluster-version --url "$RPC_URL" >/dev/null

echo "== program accounts =="
solana program show "$PROGRAM_ID" --url "$RPC_URL" | tee "$REPO/evidence/A2/00-program-show.txt"
solana program show "$MOCK_ID" --url "$RPC_URL" | tee -a "$REPO/evidence/A2/00-program-show.txt"

echo "== program test suite =="
node "$HERE/client/run-tests.mjs" --url "$RPC_URL" 2>&1 | tee "$REPO/evidence/A2/02-local-tests.txt"

echo "== script-driven e2e (no TEE) =="
node "$HERE/client/e2e-local.mjs" --url "$RPC_URL" 2>&1 | tee "$REPO/evidence/A2/03-e2e-local.txt"

echo "== suite complete =="

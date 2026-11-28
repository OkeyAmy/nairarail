#!/usr/bin/env bash
# Export the product only. No research, evidence, harness, agents or state.
# Usage: deploy/export_product.sh [destination]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${1:-/tmp/nairarail-product}"

rm -rf "$DEST"
mkdir -p "$DEST"

copy() {
  rsync -a "$@" "$DEST"/
}

# Top-level product files
for f in README.md LICENSE .gitignore; do
  [ -e "$ROOT/$f" ] && cp -a "$ROOT/$f" "$DEST/"
done

# Docs: product only (archive is gone, reports stay out)
rsync -a "$ROOT/docs/" "$DEST/docs/"

# Backend: code and tests, no runtime DB/cache
rsync -a \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude 'var/' \
  --exclude '*.db' \
  --exclude '*.db-*' \
  "$ROOT/backend/" "$DEST/backend/"

# Deploy: no secrets, no local env
rsync -a \
  --exclude '.env' \
  --exclude 'secrets/' \
  --exclude '*.pem' \
  --exclude '*.key' \
  "$ROOT/deploy/" "$DEST/deploy/"

# React frontend: source only. ``dist`` is built by Dockerfile.api or copied
# to the server after a local build; node_modules never ships.
rsync -a \
  --exclude 'node_modules/' \
  --exclude 'dist/' \
  --exclude '.vite/' \
  "$ROOT/web/" "$DEST/web/"

# Guard program: source, client, tests, IDL; no build output
rsync -a \
  --exclude 'target/' \
  --exclude 'node_modules/' \
  --exclude '*.so' \
  --exclude 'test-ledger/' \
  --exclude '*-ledger/' \
  "$ROOT/programs/" "$DEST/programs/"

# Never ship research, harness, evidence, runtime state or the old app.
for d in reports evidence harness agents bin tests state code legacy; do
  rm -rf "$DEST/$d"
done

echo "exported product to $DEST"
echo "files: $(find "$DEST" -type f | wc -l)"
du -sh "$DEST"

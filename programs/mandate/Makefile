# Mandate program — local build and test targets.
# Everything here is free and local; see ../docs and the repo constraints.

SOLANA_BIN ?= $(HOME)/.local/share/solana/install/active_release/bin
export PATH := $(SOLANA_BIN):$(PATH)
PROGRAM_ID ?= 7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8
MOCK_ID    ?= 3zgF5ThYJG3TaKdMSdDxPW3PEVFbApbRkVMVKbJ7oR2v
RPC_PORT   ?= 18899
RPC_URL    ?= http://127.0.0.1:$(RPC_PORT)
LEDGER     ?= /tmp/mandate-test-ledger
HERE       := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))

.PHONY: build build-mock check test suite e2e-local clean validator

build:
	cargo build-sbf --manifest-path $(HERE)Cargo.toml

build-mock:
	cargo build-sbf --manifest-path $(HERE)tests/fixtures/mock-route/Cargo.toml

check:
	cargo check --manifest-path $(HERE)Cargo.toml
	cargo test --manifest-path $(HERE)Cargo.toml --lib

# Full local validator suite: build both programs, boot a validator with them
# preloaded, run the program test suite and the script-driven e2e.
suite: build build-mock
	@bash $(HERE)scripts/run-local-suite.sh

validator: build build-mock
	solana-test-validator --reset --quiet --ledger $(LEDGER) --rpc-port $(RPC_PORT) \
	  --gossip-port 18800 --faucet-port 18897 --faucet-per-request-sol-cap 1000 \
  --faucet-per-time-sol-cap 100000 --dynamic-port-range 18910-18960 \
	  --bpf-program $(PROGRAM_ID) $(HERE)target/deploy/mandate.so \
	  --bpf-program $(MOCK_ID) $(HERE)tests/fixtures/mock-route/target/deploy/mock_route.so

clean:
	cargo clean --manifest-path $(HERE)Cargo.toml || true
	rm -rf $(LEDGER)

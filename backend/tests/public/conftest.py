"""Fixtures for the B5 public/console tests.

Builds a throwaway SQLite database that follows the shapes in
``backend/INTERFACE.md`` (§3), points ``NR_DB`` at it, and mounts the public and
console routers on a bare FastAPI app. No devnet, no network.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PAYER = "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3"
DESK = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"
PAYEE_1 = "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv"
PAYEE_2 = "9xQeWvG816bUx9EPfK1Wm5cM8h7E3JcM7J9bJcM8h7E3"
USDC_MINT = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
CNGN_MINT = "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg"

TX1 = "2xCtrFx3eG7XpoHUJEWGrtuWgM4esfbGTUSG3N3PCLB4TP4hUG2jYm7P8bModFQydhHQiiv4dwSPi2vtFWeXsTZ9"
TX2 = "5VfH8nQ2mKp7YbR4sT1uW3xZ6aC9dE2gJ5kM8nP1qS4tV7wY2zA5bD8cF1hJ4kL7mN9pQ2rS"
TX3 = "7JkL9mN2pQ5rS8tV1wX4yZ7aB3cD6eF9gH2jK5mN8pQ1rS4tV7wX9yZ2aB5cD8eF1gH3jK"
TX4 = "9PqR2sT5vW8xY1zA4bC7dE3fG6hJ9kL2mN5pQ8rS1tV4wX7yZ3aB6cD9eF2gH5jK8mN1pQ"

SLOT = 527197235

SCHEMA = """
CREATE TABLE payees (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    wallet TEXT NOT NULL,
    allowlisted INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE quotes (
    id TEXT PRIMARY KEY,
    payer TEXT,
    payee_id TEXT,
    amount_in_usdc INTEGER,
    rate_micro INTEGER,
    amount_out_cngn INTEGER,
    min_out_cngn INTEGER,
    fee_usdc INTEGER,
    spread_bps INTEGER,
    expires_at TEXT,
    desk TEXT,
    status TEXT
);
CREATE TABLE payouts (
    id TEXT PRIMARY KEY,
    quote_id TEXT,
    payer TEXT,
    payee_id TEXT,
    amount_in_usdc INTEGER,
    amount_out_cngn INTEGER,
    status TEXT,
    txid TEXT,
    receipt_id TEXT,
    error_code TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE receipts (
    id TEXT PRIMARY KEY,
    payout_id TEXT,
    txid TEXT,
    memo_hash TEXT,
    memo TEXT,
    legs TEXT,
    slot INTEGER,
    verified INTEGER
);
"""


def _memo(payer: str, recipient: str, usdc: str, cngn: str, nonce: str) -> str:
    return json.dumps(
        {
            "v": 1,
            "kind": "usdc-cngn-fill",
            "payer": payer,
            "desk": DESK,
            "recipient": recipient,
            "usdc": usdc,
            "cngn": cngn,
            "decimals": 6,
            "rate": "1400",
            "nonce": nonce,
            "ts": "2026-11-28T10:27:01.044Z",
        },
        separators=(",", ":"),
    )


MEMO_1 = _memo(PAYER, PAYEE_1, "5000000", "7000000000", "a7f1d1c1cac97c1f")
MEMO_2 = _memo(PAYER, PAYEE_2, "1000000", "1400000000", "b8f2e2d2dbd08d20")
MEMO_3 = "<script>alert(1)</script>"
MEMO_4 = _memo(PAYER, PAYEE_1, "7000000", "9800000000", "c9a3f3e3ecE19e31")

HASH_1 = hashlib.sha256(MEMO_1.encode("utf-8")).hexdigest()
HASH_2 = hashlib.sha256(MEMO_2.encode("utf-8")).hexdigest()
HASH_3 = hashlib.sha256(MEMO_3.encode("utf-8")).hexdigest()
HASH_4 = hashlib.sha256(MEMO_4.encode("utf-8")).hexdigest()


def _legs(mint: str, amount: str, authority: str, source: str, destination: str):
    return {
        "program": "spl-token",
        "info": {
            "authority": authority,
            "destination": destination,
            "mint": mint,
            "source": source,
            "tokenAmount": {"amount": amount, "decimals": 6},
        },
    }


LEGS_1 = [
    _legs(USDC_MINT, "5000000", PAYER, "95JWNPnEbPV7EjzWarMRh8viDc1YwKceavyaDxbVst6d", "4HFfRXb8zpRycQpfJtZErGKQfb36tsJk7xVozX7qezsX"),
    _legs(CNGN_MINT, "7000000000", DESK, "7DT5CMKvXK2WVQ83ZgmqJB8ahDgfjGRrhGUq19qTMHns", "7kdtYXsMNGfs2nm61QKZWwfJgfM83iDjUEWgHktzqRwy"),
]
LEGS_2 = [
    _legs(USDC_MINT, "1000000", PAYER, "95JWNPnEbPV7EjzWarMRh8viDc1YwKceavyaDxbVst6d", "4HFfRXb8zpRycQpfJtZErGKQfb36tsJk7xVozX7qezsX"),
    _legs(CNGN_MINT, "1400000000", DESK, "7DT5CMKvXK2WVQ83ZgmqJB8ahDgfjGRrhGUq19qTMHns", "7kdtYXsMNGfs2nm61QKZWwfJgfM83iDjUEWgHktzqRwy"),
]
LEGS_4 = [
    _legs(USDC_MINT, "7000000", PAYER, "95JWNPnEbPV7EjzWarMRh8viDc1YwKceavyaDxbVst6d", "4HFfRXb8zpRycQpfJtZErGKQfb36tsJk7xVozX7qezsX"),
    _legs(CNGN_MINT, "9800000000", DESK, "7DT5CMKvXK2WVQ83ZgmqJB8ahDgfjGRrhGUq19qTMHns", "7kdtYXsMNGfs2nm61QKZWwfJgfM83iDjUEWgHktzqRwy"),
]


@pytest.fixture()
def seed() -> dict:
    return {
        "payer": PAYER,
        "desk": DESK,
        "payee1": PAYEE_1,
        "payee2": PAYEE_2,
        "usdc_mint": USDC_MINT,
        "cngn_mint": CNGN_MINT,
        "memo": {1: MEMO_1, 2: MEMO_2, 3: MEMO_3, 4: MEMO_4},
        "hash": {1: HASH_1, 2: HASH_2, 3: HASH_3, 4: HASH_4},
        "legs": {1: LEGS_1, 2: LEGS_2, 4: LEGS_4},
        "txid": {1: TX1, 2: TX2, 3: TX3, 4: TX4},
        "slot": SLOT,
    }


@pytest.fixture()
def db(tmp_path, monkeypatch):
    """Create and seed a temp database, then point NR_DB at it."""
    path = tmp_path / "nairarail.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO payees (id, name, wallet, allowlisted, created_at) VALUES (?, ?, ?, ?, ?)",
        [
            ("p1", "Ada", PAYEE_1, 1, "2026-11-28T09:00:00Z"),
            ("p2", "Bola", PAYEE_2, 1, "2026-11-28T09:05:00Z"),
        ],
    )
    conn.executemany(
        "INSERT INTO quotes (id, payer, payee_id, amount_in_usdc, rate_micro, amount_out_cngn, "
        "min_out_cngn, fee_usdc, spread_bps, expires_at, desk, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("q1", PAYER, "p1", 5_000_000, 1_400_000_000, 7_000_000_000, 6_965_000_000, 0, 200, "2026-11-28T10:28:00Z", DESK, "filled"),
            ("q2", PAYER, "p2", 2_000_000, 1_400_000_000, 2_800_000_000, 2_786_000_000, 0, 200, "2026-11-28T10:29:00Z", DESK, "expired"),
            ("q3", PAYER, "p1", 1_000_000, 1_400_000_000, 1_400_000_000, 1_393_000_000, 0, 200, "2026-11-28T10:30:00Z", DESK, "filled"),
        ],
    )
    conn.executemany(
        "INSERT INTO payouts (id, quote_id, payer, payee_id, amount_in_usdc, amount_out_cngn, "
        "status, txid, receipt_id, error_code, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("pay1", "q1", PAYER, "p1", 5_000_000, 7_000_000_000, "settled", TX1, "r1", None, "2026-11-28T10:27:02Z", "2026-11-28T10:27:03Z"),
            ("pay2", "q2", PAYER, "p2", 2_000_000, 2_800_000_000, "failed", None, None, "DESK_INVENTORY", "2026-11-28T10:28:02Z", "2026-11-28T10:28:03Z"),
            ("pay3", "q3", PAYER, "p1", 1_000_000, 1_400_000_000, "settled", TX2, "r2", None, "2026-11-28T10:29:02Z", "2026-11-28T10:29:03Z"),
            ("pay4", "q3", PAYER, "p1", 1_000_000, 1_400_000_000, "held", TX3, "r3", None, "2026-11-28T10:30:02Z", "2026-11-28T10:30:03Z"),
        ],
    )
    conn.executemany(
        "INSERT INTO receipts (id, payout_id, txid, memo_hash, memo, legs, slot, verified) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("r1", "pay1", TX1, HASH_1, MEMO_1, json.dumps(LEGS_1), SLOT, 1),
            ("r2", "pay3", TX2, HASH_2, MEMO_2, json.dumps(LEGS_2), SLOT + 1, 1),
            ("r3", "pay4", TX3, HASH_3, MEMO_3, json.dumps([]), SLOT + 2, 0),
        ],
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("NR_DB", str(path))
    monkeypatch.setenv("NR_CHAIN_URL", "http://chain.test:8791")
    monkeypatch.setenv("NR_CLUSTER", "devnet")
    # The console is opt-in; individual tests enable it with ``dev_console``.
    monkeypatch.delenv("NR_ALLOW_DEV_AUTH", raising=False)
    monkeypatch.delenv("NR_TEST_PAYER", raising=False)
    return path


@pytest.fixture()
def dev_console(monkeypatch) -> str:
    """Enable the console harness and fix its payer for the test."""
    monkeypatch.setenv("NR_ALLOW_DEV_AUTH", "1")
    monkeypatch.setenv("NR_TEST_PAYER", PAYER)
    return PAYER


@pytest.fixture()
def client(db):
    from backend.console.router import router as console_router
    from backend.public.router import router as public_router

    app = FastAPI()
    app.include_router(public_router)
    app.include_router(console_router)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def fake_chain(monkeypatch):
    """Install a fake ``call_chain_verify``; returns a controller function."""
    import backend.public.verify as verify_module

    calls: list[dict] = []

    def install(status: str = "ok", body: dict | None = None, detail: str | None = None):
        def fake(txid: str, memo_hash: str | None) -> dict:
            calls.append({"txid": txid, "memo_hash": memo_hash})
            return {"status": status, "body": body, "detail": detail}

        monkeypatch.setattr(verify_module, "call_chain_verify", fake)

    def ok(memo: str, memo_hash: str, legs=None, slot=None, **extra):
        body = {
            "ok": True,
            "memo": memo,
            "memo_hash": memo_hash,
            "legs": legs or [],
            "slot": slot,
        }
        body.update(extra)
        install("ok", body)

    def unavailable(detail: str = "connection refused"):
        install("unavailable", None, detail)

    def not_found(detail: str = "transaction not found"):
        install("not-found", None, detail)

    install.calls = calls
    install.install = install
    install.ok = ok
    install.unavailable = unavailable
    install.not_found = not_found
    return install

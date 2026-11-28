"""SQLite persistence.

One connection per process (FastAPI's sync handlers run on a threadpool, so the
connection is opened with ``check_same_thread=False`` and every access is guarded
by an ``RLock``). WAL is on for file databases; tests can pass a temp path or
``":memory:"``.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, Sequence

from .models import (
    SPEND_STATUSES,
    UNSIGNED_BUILD_TTL_SECONDS,
    Payee,
    Payout,
    PayoutStatus,
    Quote,
    QuoteStatus,
    Receipt,
    Rule,
    assert_transition,
    new_id,
)
from .timeutil import iso_seconds_ago, utcnow_iso

SCHEMA_VERSION = 1

_MIGRATION_1 = """
CREATE TABLE IF NOT EXISTS payees (
    id          TEXT PRIMARY KEY,
    payer       TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL,
    wallet      TEXT NOT NULL,
    allowlisted INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payees_payer ON payees(payer, created_at);
CREATE INDEX IF NOT EXISTS idx_payees_wallet ON payees(payer, wallet);

CREATE TABLE IF NOT EXISTS quotes (
    id              TEXT PRIMARY KEY,
    payer           TEXT NOT NULL,
    payee_id        TEXT NOT NULL,
    amount_in_usdc  INTEGER NOT NULL,
    rate_micro      INTEGER NOT NULL,
    amount_out_cngn INTEGER NOT NULL,
    min_out_cngn    INTEGER NOT NULL,
    fee_usdc        INTEGER NOT NULL,
    spread_bps      INTEGER NOT NULL,
    expires_at      INTEGER NOT NULL,
    desk            TEXT NOT NULL,
    status          TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quotes_payer ON quotes(payer, created_at);
CREATE INDEX IF NOT EXISTS idx_quotes_status ON quotes(status);

CREATE TABLE IF NOT EXISTS batches (
    id         TEXT PRIMARY KEY,
    payer      TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payouts (
    id              TEXT PRIMARY KEY,
    quote_id        TEXT NOT NULL,
    payer           TEXT NOT NULL,
    payee_id        TEXT NOT NULL,
    amount_in_usdc  INTEGER NOT NULL,
    amount_out_cngn INTEGER NOT NULL,
    status          TEXT NOT NULL,
    txid            TEXT,
    receipt_id      TEXT,
    error_code      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    unsigned_tx     TEXT,
    batch_id        TEXT,
    memo            TEXT,
    memo_hash       TEXT
);
CREATE INDEX IF NOT EXISTS idx_payouts_payer ON payouts(payer, created_at);
CREATE INDEX IF NOT EXISTS idx_payouts_status ON payouts(status);
CREATE INDEX IF NOT EXISTS idx_payouts_batch ON payouts(batch_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_payouts_quote ON payouts(quote_id);

CREATE TABLE IF NOT EXISTS receipts (
    id         TEXT PRIMARY KEY,
    payout_id  TEXT NOT NULL,
    txid       TEXT NOT NULL,
    memo_hash  TEXT NOT NULL,
    memo       TEXT NOT NULL,
    legs       TEXT NOT NULL,
    slot       INTEGER NOT NULL DEFAULT 0,
    verified   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_receipts_payout ON receipts(payout_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_receipts_txid ON receipts(txid);

CREATE TABLE IF NOT EXISTS rules (
    id                     TEXT PRIMARY KEY,
    payer                  TEXT NOT NULL,
    per_payout_cap_usdc    INTEGER NOT NULL,
    weekly_cap_usdc        INTEGER NOT NULL,
    min_rate_micro         INTEGER NOT NULL,
    approval_threshold_usdc INTEGER NOT NULL,
    payee_allowlist        TEXT NOT NULL,
    expires_at             INTEGER,
    version                INTEGER NOT NULL,
    signature              TEXT,
    created_at             TEXT NOT NULL,
    active                 INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_rules_payer ON rules(payer, version);
CREATE UNIQUE INDEX IF NOT EXISTS idx_rules_version ON rules(payer, version);

CREATE TABLE IF NOT EXISTS nonces (
    nonce      TEXT PRIMARY KEY,
    wallet     TEXT NOT NULL,
    message    TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    used       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nonces_wallet ON nonces(wallet);

CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY,
    payer      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tokens_payer ON tokens(payer);

CREATE TABLE IF NOT EXISTS metrics (
    key   TEXT PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0
);
"""

_MIGRATION_2 = """
CREATE TABLE IF NOT EXISTS vaults (
    payer       TEXT PRIMARY KEY,
    mandate     TEXT NOT NULL,
    vault_token TEXT NOT NULL,
    tracker     TEXT NOT NULL,
    attestation TEXT NOT NULL,
    agent       TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
"""

MIGRATIONS: dict[int, str] = {1: _MIGRATION_1, 2: _MIGRATION_2}


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _loads(value: str | None) -> Any:
    if not value:
        return None
    return json.loads(value)


class Store:
    """Owns the SQLite connection and the repositories."""

    def __init__(self, path: str | Path = "backend/var/nairarail.db") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.path,
            check_same_thread=False,
            timeout=15.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._configure()
        self.migrate()

        self.payees = PayeeRepo(self)
        self.quotes = QuoteRepo(self)
        self.payouts = PayoutRepo(self)
        self.receipts = ReceiptRepo(self)
        self.rules = RuleRepo(self)
        self.nonces = NonceRepo(self)
        self.tokens = TokenRepo(self)
        self.metrics = MetricRepo(self)
        self.batches = BatchRepo(self)
        self.wallet_links = WalletLinkRepo(self)
        self.vaults = VaultRepo(self)

    # ------------------------------------------------------------------ plumbing
    def _configure(self) -> None:
        cur = self._conn.cursor()
        cur.execute("PRAGMA foreign_keys = ON")
        cur.execute("PRAGMA busy_timeout = 15000")
        if self.path != ":memory:":
            cur.execute("PRAGMA journal_mode = WAL")
        cur.execute("PRAGMA synchronous = NORMAL")
        cur.close()

    def migrate(self) -> int:
        cur = self._conn.cursor()
        current = int(cur.execute("PRAGMA user_version").fetchone()[0])
        for version in sorted(MIGRATIONS):
            if version <= current:
                continue
            with self._conn:
                self._conn.executescript(MIGRATIONS[version])
                self._conn.execute(f"PRAGMA user_version = {int(version)}")
            current = version
        cur.close()
        return current

    def execute(
        self, sql: str, params: Sequence[Any] = (), *, commit: bool = True
    ) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            if commit:
                self._conn.commit()
            return cur

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, tuple(params)).fetchall())

    def query_one(
        self, sql: str, params: Sequence[Any] = ()
    ) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchone()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class _Repo:
    def __init__(self, store: Store) -> None:
        self._store = store
        self._lock = store._lock

    def _one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        return self._store.query_one(sql, params)

    def _all(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return self._store.query(sql, params)

    def _write(
        self, sql: str, params: Sequence[Any] = ()
    ) -> sqlite3.Cursor:
        with self._lock:
            cur = self._store._conn.execute(sql, tuple(params))
            self._store._conn.commit()
            return cur


# --------------------------------------------------------------------- payees
def _payee(row: sqlite3.Row) -> Payee:
    return Payee(
        id=row["id"],
        name=row["name"],
        wallet=row["wallet"],
        allowlisted=bool(row["allowlisted"]),
        created_at=row["created_at"],
        payer=row["payer"],
    )


class PayeeRepo(_Repo):
    def create(
        self,
        *,
        payer: str,
        name: str,
        wallet: str,
        allowlisted: bool = True,
        payee_id: str | None = None,
        created_at: str | None = None,
    ) -> Payee:
        payee = Payee(
            id=payee_id or new_id("payee"),
            name=name.strip(),
            wallet=wallet.strip(),
            allowlisted=bool(allowlisted),
            created_at=created_at or utcnow_iso(),
            payer=payer,
        )
        self._write(
            """
            INSERT INTO payees (id, payer, name, wallet, allowlisted, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                payee.id,
                payee.payer,
                payee.name,
                payee.wallet,
                int(payee.allowlisted),
                payee.created_at,
            ),
        )
        self._store.metrics.incr("payees.created")
        return payee

    def get(self, payee_id: str) -> Payee | None:
        row = self._one("SELECT * FROM payees WHERE id = ?", (payee_id,))
        return _payee(row) if row else None

    def get_for_payer(self, payee_id: str, payer: str) -> Payee | None:
        row = self._one(
            "SELECT * FROM payees WHERE id = ? AND payer = ?", (payee_id, payer)
        )
        return _payee(row) if row else None

    def find_by_wallet(self, payer: str, wallet: str) -> Payee | None:
        row = self._one(
            "SELECT * FROM payees WHERE payer = ? AND wallet = ? ORDER BY created_at ASC LIMIT 1",
            (payer, wallet),
        )
        return _payee(row) if row else None

    def list(self, payer: str) -> list[Payee]:
        return [
            _payee(row)
            for row in self._all(
                "SELECT * FROM payees WHERE payer = ? ORDER BY created_at ASC, name ASC",
                (payer,),
            )
        ]

    def update(
        self,
        payee_id: str,
        payer: str,
        *,
        name: str | None = None,
        wallet: str | None = None,
        allowlisted: bool | None = None,
    ) -> Payee | None:
        changes: dict[str, Any] = {}
        if name is not None:
            changes["name"] = name.strip()
        if wallet is not None:
            changes["wallet"] = wallet.strip()
        if allowlisted is not None:
            changes["allowlisted"] = int(bool(allowlisted))
        if not changes:
            return self.get_for_payer(payee_id, payer)

        assignments = ", ".join(f"{key} = ?" for key in changes)
        cur = self._write(
            f"UPDATE payees SET {assignments} WHERE id = ? AND payer = ?",
            (*changes.values(), payee_id, payer),
        )
        return self.get_for_payer(payee_id, payer) if cur.rowcount else None

    def delete(self, payee_id: str, payer: str) -> bool:
        cur = self._write(
            "DELETE FROM payees WHERE id = ? AND payer = ?", (payee_id, payer)
        )
        return cur.rowcount == 1


# --------------------------------------------------------------------- quotes
def _quote(row: sqlite3.Row) -> Quote:
    return Quote(
        id=row["id"],
        payer=row["payer"],
        payee_id=row["payee_id"],
        amount_in_usdc=row["amount_in_usdc"],
        rate_micro=row["rate_micro"],
        amount_out_cngn=row["amount_out_cngn"],
        min_out_cngn=row["min_out_cngn"],
        fee_usdc=row["fee_usdc"],
        spread_bps=row["spread_bps"],
        expires_at=row["expires_at"],
        desk=row["desk"],
        status=QuoteStatus(row["status"]),
        created_at=row["created_at"],
    )


class QuoteRepo(_Repo):
    def create(self, quote: Quote) -> Quote:
        self._write(
            """
            INSERT INTO quotes (
                id, payer, payee_id, amount_in_usdc, rate_micro,
                amount_out_cngn, min_out_cngn, fee_usdc, spread_bps,
                expires_at, desk, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quote.id,
                quote.payer,
                quote.payee_id,
                quote.amount_in_usdc,
                quote.rate_micro,
                quote.amount_out_cngn,
                quote.min_out_cngn,
                quote.fee_usdc,
                quote.spread_bps,
                quote.expires_at,
                quote.desk,
                QuoteStatus(quote.status).value,
                quote.created_at or utcnow_iso(),
            ),
        )
        return self.get(quote.id)  # type: ignore[return-value]

    def get(self, quote_id: str) -> Quote | None:
        row = self._one("SELECT * FROM quotes WHERE id = ?", (quote_id,))
        return _quote(row) if row else None

    def get_for_payer(self, quote_id: str, payer: str) -> Quote | None:
        row = self._one(
            "SELECT * FROM quotes WHERE id = ? AND payer = ?", (quote_id, payer)
        )
        return _quote(row) if row else None

    def list(self, payer: str, *, limit: int = 100) -> list[Quote]:
        return [
            _quote(row)
            for row in self._all(
                "SELECT * FROM quotes WHERE payer = ? ORDER BY created_at DESC LIMIT ?",
                (payer, int(limit)),
            )
        ]

    def set_status(self, quote_id: str, status: QuoteStatus | str) -> None:
        self._write(
            "UPDATE quotes SET status = ? WHERE id = ?",
            (QuoteStatus(status).value, quote_id),
        )

    def set_expires_at(self, quote_id: str, expires_at: int) -> None:
        """Test/worker helper to force a quote past its expiry."""

        self._write(
            "UPDATE quotes SET expires_at = ? WHERE id = ?", (int(expires_at), quote_id)
        )

    def expire_due(self, now_epoch: int) -> int:
        cur = self._write(
            "UPDATE quotes SET status = 'expired' WHERE status = 'live' AND expires_at <= ?",
            (int(now_epoch),),
        )
        return cur.rowcount


# -------------------------------------------------------------------- payouts
class PayoutRepo(_Repo):
    def create(self, payout: Payout) -> Payout:
        now = utcnow_iso()
        self._write(
            """
            INSERT INTO payouts (
                id, quote_id, payer, payee_id, amount_in_usdc, amount_out_cngn,
                status, txid, receipt_id, error_code, created_at, updated_at,
                unsigned_tx, batch_id, memo, memo_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payout.id,
                payout.quote_id,
                payout.payer,
                payout.payee_id,
                payout.amount_in_usdc,
                payout.amount_out_cngn,
                PayoutStatus(payout.status).value,
                payout.txid,
                payout.receipt_id,
                payout.error_code,
                payout.created_at or now,
                payout.updated_at or now,
                payout.unsigned_tx,
                payout.batch_id,
                payout.memo,
                payout.memo_hash,
            ),
        )
        return self.get(payout.id)  # type: ignore[return-value]

    def get(self, payout_id: str) -> Payout | None:
        row = self._one("SELECT * FROM payouts WHERE id = ?", (payout_id,))
        return _payout(row) if row else None

    def get_for_payer(self, payout_id: str, payer: str) -> Payout | None:
        row = self._one(
            "SELECT * FROM payouts WHERE id = ? AND payer = ?", (payout_id, payer)
        )
        return _payout(row) if row else None

    def get_by_quote(self, quote_id: str) -> Payout | None:
        row = self._one("SELECT * FROM payouts WHERE quote_id = ?", (quote_id,))
        return _payout(row) if row else None

    def list(
        self,
        payer: str,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[Payout]:
        if status:
            rows = self._all(
                "SELECT * FROM payouts WHERE payer = ? AND status = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (payer, status, int(limit)),
            )
        else:
            rows = self._all(
                "SELECT * FROM payouts WHERE payer = ? ORDER BY created_at DESC LIMIT ?",
                (payer, int(limit)),
            )
        return [_payout(row) for row in rows]

    def list_by_batch(self, batch_id: str) -> list[Payout]:
        return [
            _payout(row)
            for row in self._all(
                "SELECT * FROM payouts WHERE batch_id = ? ORDER BY created_at ASC",
                (batch_id,),
            )
        ]

    def _update(self, payout_id: str, changes: dict[str, Any]) -> Payout | None:
        if not changes:
            return self.get(payout_id)
        changes["updated_at"] = utcnow_iso()
        assignments = ", ".join(f"{key} = ?" for key in changes)
        self._write(
            f"UPDATE payouts SET {assignments} WHERE id = ?",
            (*changes.values(), payout_id),
        )
        return self.get(payout_id)

    def transition(
        self,
        payout_id: str,
        next_status: PayoutStatus | str,
        **fields: Any,
    ) -> Payout:
        current = self.get(payout_id)
        if current is None:
            raise KeyError(payout_id)
        assert_transition(current.status, next_status)
        changes = dict(fields)
        changes["status"] = PayoutStatus(next_status).value
        updated = self._update(payout_id, changes)
        assert updated is not None
        return updated

    def weekly_spend(
        self, payer: str, *, since_iso: str, built_since_iso: str | None = None
    ) -> int:
        """USDC reserved against the weekly cap.

        Signed, submitted, settled and unknown payouts reserve the cap for the
        whole window. A ``built`` payout has not moved money and cannot without
        the payer's signature, so it reserves only while it is still fresh;
        abandoned builds release their reservation after the TTL.
        """

        if built_since_iso is None:
            built_since_iso = iso_seconds_ago(UNSIGNED_BUILD_TTL_SECONDS)
        committed = tuple(
            status for status in SPEND_STATUSES if status != PayoutStatus.BUILT.value
        )
        placeholders = ", ".join("?" for _ in committed)
        row = self._one(
            f"SELECT COALESCE(SUM(amount_in_usdc), 0) AS total FROM payouts "
            f"WHERE payer = ? AND created_at >= ? AND "
            f"(status IN ({placeholders}) OR "
            f"(status = ? AND created_at >= ?))",
            (
                payer,
                since_iso,
                *committed,
                PayoutStatus.BUILT.value,
                built_since_iso,
            ),
        )
        return int(row["total"]) if row else 0

    def count(self, status: str | None = None) -> int:
        if status:
            row = self._one(
                "SELECT COUNT(*) AS n FROM payouts WHERE status = ?", (status,)
            )
        else:
            row = self._one("SELECT COUNT(*) AS n FROM payouts")
        return int(row["n"]) if row else 0

    def sum_settled(self) -> tuple[int, int]:
        row = self._one(
            "SELECT COALESCE(SUM(amount_in_usdc), 0) AS usdc, "
            "COALESCE(SUM(amount_out_cngn), 0) AS cngn "
            "FROM payouts WHERE status = 'settled'"
        )
        if not row:
            return 0, 0
        return int(row["usdc"]), int(row["cngn"])


def _payout(row: sqlite3.Row) -> Payout:
    return Payout(
        id=row["id"],
        quote_id=row["quote_id"],
        payer=row["payer"],
        payee_id=row["payee_id"],
        amount_in_usdc=row["amount_in_usdc"],
        amount_out_cngn=row["amount_out_cngn"],
        status=PayoutStatus(row["status"]),
        txid=row["txid"],
        receipt_id=row["receipt_id"],
        error_code=row["error_code"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        unsigned_tx=row["unsigned_tx"],
        batch_id=row["batch_id"],
        memo=row["memo"],
        memo_hash=row["memo_hash"],
    )


# ------------------------------------------------------------------- receipts
def _receipt(row: sqlite3.Row) -> Receipt:
    return Receipt(
        id=row["id"],
        payout_id=row["payout_id"],
        txid=row["txid"],
        memo_hash=row["memo_hash"],
        memo=row["memo"],
        legs=_loads(row["legs"]) or [],
        slot=int(row["slot"]),
        verified=bool(row["verified"]),
        created_at=row["created_at"],
    )


class ReceiptRepo(_Repo):
    def create(self, receipt: Receipt) -> Receipt:
        self._write(
            """
            INSERT INTO receipts (
                id, payout_id, txid, memo_hash, memo, legs, slot, verified, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt.id,
                receipt.payout_id,
                receipt.txid,
                receipt.memo_hash,
                receipt.memo,
                _json(receipt.legs),
                int(receipt.slot),
                int(receipt.verified),
                receipt.created_at or utcnow_iso(),
            ),
        )
        self._store.metrics.incr("receipts.created")
        return self.get(receipt.id)  # type: ignore[return-value]

    def get(self, receipt_id: str) -> Receipt | None:
        row = self._one("SELECT * FROM receipts WHERE id = ?", (receipt_id,))
        return _receipt(row) if row else None

    def get_by_payout(self, payout_id: str) -> Receipt | None:
        row = self._one(
            "SELECT * FROM receipts WHERE payout_id = ? ORDER BY created_at DESC LIMIT 1",
            (payout_id,),
        )
        return _receipt(row) if row else None

    def list(self, *, limit: int = 100) -> list[Receipt]:
        return [
            _receipt(row)
            for row in self._all(
                "SELECT * FROM receipts ORDER BY created_at DESC LIMIT ?", (int(limit),)
            )
        ]

    def mark_verified(self, receipt_id: str, verified: bool) -> None:
        self._write(
            "UPDATE receipts SET verified = ? WHERE id = ?",
            (int(bool(verified)), receipt_id),
        )


# ---------------------------------------------------------------------- rules
def _rule(row: sqlite3.Row) -> Rule:
    return Rule(
        id=row["id"],
        payer=row["payer"],
        per_payout_cap_usdc=row["per_payout_cap_usdc"],
        weekly_cap_usdc=row["weekly_cap_usdc"],
        min_rate_micro=row["min_rate_micro"],
        approval_threshold_usdc=row["approval_threshold_usdc"],
        payee_allowlist=_loads(row["payee_allowlist"]) or [],
        expires_at=row["expires_at"],
        version=row["version"],
        signature=row["signature"],
        created_at=row["created_at"],
        active=bool(row["active"]),
    )


class RuleRepo(_Repo):
    def create(
        self,
        *,
        payer: str,
        per_payout_cap_usdc: int,
        weekly_cap_usdc: int,
        min_rate_micro: int = 0,
        approval_threshold_usdc: int = 0,
        payee_allowlist: Iterable[str] = (),
        expires_at: int | None = None,
        signature: str | None = None,
    ) -> Rule:
        with self._lock:
            row = self._store._conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM rules WHERE payer = ?",
                (payer,),
            ).fetchone()
            version = int(row["v"]) + 1
            self._store._conn.execute(
                "UPDATE rules SET active = 0 WHERE payer = ? AND active = 1", (payer,)
            )
            rule = Rule(
                id=new_id("rule"),
                payer=payer,
                per_payout_cap_usdc=int(per_payout_cap_usdc),
                weekly_cap_usdc=int(weekly_cap_usdc),
                min_rate_micro=int(min_rate_micro),
                approval_threshold_usdc=int(approval_threshold_usdc),
                payee_allowlist=[str(item) for item in payee_allowlist],
                expires_at=expires_at,
                version=version,
                signature=signature,
                created_at=utcnow_iso(),
                active=True,
            )
            self._store._conn.execute(
                """
                INSERT INTO rules (
                    id, payer, per_payout_cap_usdc, weekly_cap_usdc, min_rate_micro,
                    approval_threshold_usdc, payee_allowlist, expires_at, version,
                    signature, created_at, active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    rule.id,
                    rule.payer,
                    rule.per_payout_cap_usdc,
                    rule.weekly_cap_usdc,
                    rule.min_rate_micro,
                    rule.approval_threshold_usdc,
                    _json(rule.payee_allowlist),
                    rule.expires_at,
                    rule.version,
                    rule.signature,
                    rule.created_at,
                ),
            )
            self._store._conn.commit()
            self._store.metrics.incr("rules.created")
        return rule

    def get(self, rule_id: str) -> Rule | None:
        row = self._one("SELECT * FROM rules WHERE id = ?", (rule_id,))
        return _rule(row) if row else None

    def latest(self, payer: str) -> Rule | None:
        row = self._one(
            "SELECT * FROM rules WHERE payer = ? AND active = 1 "
            "ORDER BY version DESC LIMIT 1",
            (payer,),
        )
        return _rule(row) if row else None

    def latest_any(self, payer: str) -> Rule | None:
        """The newest rule version, active or paused."""

        row = self._one(
            "SELECT * FROM rules WHERE payer = ? ORDER BY version DESC LIMIT 1",
            (payer,),
        )
        return _rule(row) if row else None

    def set_active(self, rule_id: str, payer: str, active: bool) -> Rule | None:
        """Toggle one existing rule without changing caps or version."""

        with self._lock:
            if active:
                self._store._conn.execute(
                    "UPDATE rules SET active = 0 WHERE payer = ? AND active = 1",
                    (payer,),
                )
            cursor = self._store._conn.execute(
                "UPDATE rules SET active = ? WHERE id = ? AND payer = ?",
                (int(bool(active)), rule_id, payer),
            )
            self._store._conn.commit()
        return self.get(rule_id) if cursor.rowcount else None

    def list(self, payer: str) -> list[Rule]:
        return [
            _rule(row)
            for row in self._all(
                "SELECT * FROM rules WHERE payer = ? ORDER BY version DESC", (payer,)
            )
        ]

    def deactivate(self, payer: str) -> int:
        cur = self._write(
            "UPDATE rules SET active = 0 WHERE payer = ? AND active = 1", (payer,)
        )
        return cur.rowcount


# --------------------------------------------------------------------- nonces
class NonceRepo(_Repo):
    def create(
        self,
        *,
        nonce: str,
        wallet: str,
        message: str,
        expires_at: int,
    ) -> None:
        self._write(
            """
            INSERT INTO nonces (nonce, wallet, message, expires_at, used, created_at)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            (nonce, wallet, message, int(expires_at), utcnow_iso()),
        )

    def get(self, nonce: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM nonces WHERE nonce = ?", (nonce,))
        if not row:
            return None
        return {
            "nonce": row["nonce"],
            "wallet": row["wallet"],
            "message": row["message"],
            "expires_at": int(row["expires_at"]),
            "used": bool(row["used"]),
            "created_at": row["created_at"],
        }

    def consume(self, nonce: str, wallet: str, now_epoch: int) -> bool:
        cur = self._write(
            "UPDATE nonces SET used = 1 "
            "WHERE nonce = ? AND wallet = ? AND used = 0 AND expires_at > ?",
            (nonce, wallet, int(now_epoch)),
        )
        return cur.rowcount == 1

    def purge(self, now_epoch: int) -> int:
        cur = self._write("DELETE FROM nonces WHERE expires_at <= ?", (int(now_epoch),))
        return cur.rowcount


# --------------------------------------------------------------------- tokens
class TokenRepo(_Repo):
    def create(self, *, token_hash: str, payer: str, expires_at: int) -> None:
        self._write(
            """
            INSERT INTO tokens (token_hash, payer, created_at, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            (token_hash, payer, utcnow_iso(), int(expires_at)),
        )

    def get(self, token_hash: str, now_epoch: int) -> str | None:
        row = self._one(
            "SELECT payer FROM tokens WHERE token_hash = ? AND expires_at > ?",
            (token_hash, int(now_epoch)),
        )
        return str(row["payer"]) if row else None

    def revoke(self, token_hash: str) -> bool:
        cur = self._write("DELETE FROM tokens WHERE token_hash = ?", (token_hash,))
        return cur.rowcount == 1

    def purge(self, now_epoch: int) -> int:
        cur = self._write("DELETE FROM tokens WHERE expires_at <= ?", (int(now_epoch),))
        return cur.rowcount


# --------------------------------------------------------------------- vaults
class VaultRepo:
    """One mandate vault per payer, created by the owner's wallet."""

    def __init__(self, store: "Store") -> None:
        self._store = store

    def upsert(
        self,
        *,
        payer: str,
        mandate: str,
        vault_token: str,
        tracker: str,
        attestation: str,
        agent: str,
    ) -> dict[str, Any]:
        with self._store._lock:
            self._store._conn.execute(
                """
                INSERT INTO vaults (payer, mandate, vault_token, tracker, attestation, agent, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(payer) DO UPDATE SET
                    mandate = excluded.mandate,
                    vault_token = excluded.vault_token,
                    tracker = excluded.tracker,
                    attestation = excluded.attestation,
                    agent = excluded.agent
                """,
                (payer, mandate, vault_token, tracker, attestation, agent, utcnow_iso()),
            )
            self._store._conn.commit()
        record = self.get(payer)
        assert record is not None
        return record

    def get(self, payer: str) -> dict[str, Any] | None:
        row = self._store.query_one(
            "SELECT payer, mandate, vault_token, tracker, attestation, agent, created_at "
            "FROM vaults WHERE payer = ?",
            (payer,),
        )
        return dict(row) if row else None

    def delete(self, payer: str) -> bool:
        with self._store._lock:
            cur = self._store._conn.execute(
                "DELETE FROM vaults WHERE payer = ?", (payer,)
            )
            self._store._conn.commit()
        return cur.rowcount == 1


# -------------------------------------------------------------------- metrics
class MetricRepo(_Repo):
    def incr(self, key: str, amount: int = 1) -> int:
        with self._lock:
            self._store._conn.execute(
                """
                INSERT INTO metrics (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = value + excluded.value
                """,
                (key, int(amount)),
            )
            self._store._conn.commit()
            row = self._store._conn.execute(
                "SELECT value FROM metrics WHERE key = ?", (key,)
            ).fetchone()
            return int(row["value"]) if row else 0

    def get(self, key: str, default: int = 0) -> int:
        row = self._one("SELECT value FROM metrics WHERE key = ?", (key,))
        return int(row["value"]) if row else default

    def all(self) -> dict[str, int]:
        return {
            str(row["key"]): int(row["value"])
            for row in self._all("SELECT key, value FROM metrics ORDER BY key")
        }


# -------------------------------------------------------------------- batches
class BatchRepo(_Repo):
    def create(self, *, payer: str) -> str:
        batch_id = new_id("batch")
        self._write(
            "INSERT INTO batches (id, payer, created_at) VALUES (?, ?, ?)",
            (batch_id, payer, utcnow_iso()),
        )
        return batch_id


# --------------------------------------------------------------- wallet links
class WalletLinkRepo(_Repo):
    """Read-only view of the link tables owned by B9 and B6.

    B9 keeps ``wallet_links(telegram_user_id, wallet, created_at)``; B6 keeps
    ``telegram_links(telegram_user_id, payer_wallet, created_at)``. This repo
    never creates or writes either table; it only resolves the linked wallet for
    bot service authentication.
    """

    _SOURCES: tuple[tuple[str, str], ...] = (
        ("wallet_links", "wallet"),
        ("telegram_links", "payer_wallet"),
    )

    def _has_table(self, table: str) -> bool:
        row = self._one(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        )
        return row is not None

    def wallet_for_telegram(self, telegram_user_id: str | int) -> str | None:
        user_id = str(telegram_user_id).strip()
        if not user_id:
            return None
        for table, column in self._SOURCES:
            if not self._has_table(table):
                continue
            # Table and column names are constants, never request input.
            row = self._one(
                f'SELECT "{column}" AS wallet FROM "{table}" '
                "WHERE CAST(telegram_user_id AS TEXT) = ? "
                "ORDER BY created_at DESC LIMIT 1",
                (user_id,),
            )
            if row is not None and row["wallet"]:
                return str(row["wallet"]).strip()
        return None


__all__ = [
    "BatchRepo",
    "MIGRATIONS",
    "MetricRepo",
    "NonceRepo",
    "PayeeRepo",
    "PayoutRepo",
    "QuoteRepo",
    "ReceiptRepo",
    "RuleRepo",
    "SCHEMA_VERSION",
    "Store",
    "TokenRepo",
    "WalletLinkRepo",
]

"""SQLite storage for the wallet link flow.

Two tables live in the same ``NR_DB`` the rest of the backend uses. They are
created idempotently and nothing else is dropped or migrated:

    link_codes(code, telegram_user_id, expires_at, used_at)
    wallet_links(telegram_user_id, wallet, created_at)

``expires_at`` and ``used_at`` are integer Unix seconds (UTC). ``created_at`` is
an ISO-8601 string ending in ``Z`` so it sorts lexicographically.

The connection is one per store instance, opened with
``check_same_thread=False`` and guarded by an ``RLock`` -- the same pattern as
``backend/telegram/store.py`` and ``backend/core/store.py``.

If ``telegram_links`` already exists (the bot owns it), a successful link is
also mirrored there so ``/link``-less bots see the wallet without a code change.
The mirror is best-effort and never creates that table itself.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..config import DEFAULTS

_SCHEMA = """
CREATE TABLE IF NOT EXISTS link_codes (
    code             TEXT PRIMARY KEY,
    telegram_user_id INTEGER NOT NULL,
    expires_at       INTEGER NOT NULL,
    used_at          INTEGER
);

CREATE INDEX IF NOT EXISTS idx_link_codes_user
    ON link_codes(telegram_user_id);

CREATE TABLE IF NOT EXISTS wallet_links (
    telegram_user_id INTEGER PRIMARY KEY,
    wallet           TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_wallet_links_wallet
    ON wallet_links(wallet);
"""


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def default_db_path() -> str:
    """``NR_DB`` from the environment, else the shared dev default."""

    value = (os.environ.get("NR_DB") or "").strip()
    return value or DEFAULTS["NR_DB"]


@dataclass(frozen=True, slots=True)
class LinkCode:
    code: str
    telegram_user_id: int
    expires_at: int
    used_at: int | None = None

    @property
    def used(self) -> bool:
        return self.used_at is not None

    def expired(self, now_epoch: int) -> bool:
        return int(self.expires_at) <= int(now_epoch)


class LinkStore:
    """Thread-safe wrapper around the link tables in one SQLite database."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = str(path) if path is not None else default_db_path()
        self._lock = threading.RLock()
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout = 10000")
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # ------------------------------------------------------------------ codes
    def create_code(
        self,
        code: str,
        telegram_user_id: int,
        expires_at: int,
    ) -> LinkCode:
        """Insert a code. Raises ``sqlite3.IntegrityError`` on a collision."""

        value = str(code).strip().upper()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO link_codes (code, telegram_user_id, expires_at, used_at)
                VALUES (?, ?, ?, NULL)
                """,
                (value, int(telegram_user_id), int(expires_at)),
            )
            self._conn.commit()
        return LinkCode(
            code=value,
            telegram_user_id=int(telegram_user_id),
            expires_at=int(expires_at),
            used_at=None,
        )

    def get_code(self, code: str) -> LinkCode | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT code, telegram_user_id, expires_at, used_at "
                "FROM link_codes WHERE code = ?",
                (str(code).strip().upper(),),
            ).fetchone()
        return _code(row) if row else None

    def code_exists(self, code: str) -> bool:
        return self.get_code(code) is not None

    def consume_code(self, code: str, now_epoch: int) -> bool:
        """Atomically mark an unused, unexpired code as used."""

        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE link_codes SET used_at = ?
                WHERE code = ? AND used_at IS NULL AND expires_at > ?
                """,
                (int(now_epoch), str(code).strip().upper(), int(now_epoch)),
            )
            self._conn.commit()
        return cursor.rowcount == 1

    def delete_code(self, code: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM link_codes WHERE code = ?",
                (str(code).strip().upper(),),
            )
            self._conn.commit()
        return cursor.rowcount == 1

    # ------------------------------------------------------------- wallet links
    def link_wallet(
        self,
        telegram_user_id: int,
        wallet: str,
        created_at: str | None = None,
    ) -> None:
        value = str(wallet).strip()
        if not value:
            raise ValueError("wallet must not be empty")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO wallet_links (telegram_user_id, wallet, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    wallet     = excluded.wallet,
                    created_at = excluded.created_at
                """,
                (int(telegram_user_id), value, created_at or utcnow_iso()),
            )
            self._conn.commit()

    def wallet_for(self, telegram_user_id: int) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT wallet FROM wallet_links WHERE telegram_user_id = ?",
                (int(telegram_user_id),),
            ).fetchone()
        return str(row["wallet"]) if row else None

    def unlink_wallet(self, telegram_user_id: int) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM wallet_links WHERE telegram_user_id = ?",
                (int(telegram_user_id),),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    def find_by_wallet(self, wallet: str) -> list[int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT telegram_user_id FROM wallet_links "
                "WHERE wallet = ? ORDER BY created_at",
                (str(wallet).strip(),),
            ).fetchall()
        return [int(row["telegram_user_id"]) for row in rows]

    # ------------------------------------------------------------- bot interop
    def _has_table(self, name: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                (name,),
            ).fetchone()
        return row is not None

    def telegram_wallet_for(self, telegram_user_id: int) -> str | None:
        """Fallback read of the bot's own ``telegram_links`` table, if present."""

        if not self._has_table("telegram_links"):
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT payer_wallet FROM telegram_links WHERE telegram_user_id = ?",
                (int(telegram_user_id),),
            ).fetchone()
        return str(row["payer_wallet"]) if row else None

    def mirror_telegram_link(self, telegram_user_id: int, wallet: str) -> bool:
        """Keep the bot's identity table in sync when it exists.

        The bot reads ``telegram_links(telegram_user_id, payer_wallet,
        created_at)``. Writing it here means a wallet linked through the browser
        is immediately usable by ``/pay`` and friends. If the table is absent we
        do nothing -- this module never creates another owner's schema.
        """

        if not self._has_table("telegram_links"):
            return False
        value = str(wallet).strip()
        if not value:
            raise ValueError("wallet must not be empty")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO telegram_links (telegram_user_id, payer_wallet, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    payer_wallet = excluded.payer_wallet,
                    created_at   = excluded.created_at
                """,
                (int(telegram_user_id), value, utcnow_iso()),
            )
            self._conn.commit()
        return True

    # ------------------------------------------------------------------- misc
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "LinkStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _code(row: sqlite3.Row) -> LinkCode:
    used_at = row["used_at"]
    return LinkCode(
        code=str(row["code"]),
        telegram_user_id=int(row["telegram_user_id"]),
        expires_at=int(row["expires_at"]),
        used_at=int(used_at) if used_at is not None else None,
    )


_STORES: dict[str, LinkStore] = {}
_STORES_LOCK = threading.Lock()


def get_store(path: str | Path | None = None) -> LinkStore:
    """Return a cached store for ``path`` (or the configured ``NR_DB``)."""

    resolved = str(path) if path is not None else default_db_path()
    if resolved == ":memory:":
        return LinkStore(resolved)
    with _STORES_LOCK:
        store = _STORES.get(resolved)
        if store is None:
            store = LinkStore(resolved)
            _STORES[resolved] = store
        return store


def clear_store_cache() -> None:
    """Close and forget cached stores (tests and config reloads)."""

    with _STORES_LOCK:
        stores = list(_STORES.values())
        _STORES.clear()
    for store in stores:
        try:
            store.close()
        except sqlite3.Error:  # pragma: no cover - already closed
            pass


__all__ = [
    "LinkCode",
    "LinkStore",
    "clear_store_cache",
    "default_db_path",
    "get_store",
    "utcnow_iso",
]

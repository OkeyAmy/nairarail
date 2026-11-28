"""SQLite storage for Telegram identities and per-chat state.

The same ``NR_DB`` the API uses is fine: every table here is prefixed
``telegram_`` and created idempotently. A link is the entire identity model for
this layer — no keys, no tokens, no passwords.

    telegram_links(telegram_user_id, payer_wallet, created_at)

``telegram_state`` holds small per-chat switches such as ``paused`` and the
settings the bot owns (``notifications``, ``language``). It exists so
``/pause``, ``/resume`` and ``/settings`` survive a bot restart.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS telegram_links (
    telegram_user_id INTEGER PRIMARY KEY,
    payer_wallet     TEXT NOT NULL,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_telegram_links_wallet
    ON telegram_links(payer_wallet);

CREATE TABLE IF NOT EXISTS telegram_state (
    telegram_user_id INTEGER NOT NULL,
    key              TEXT NOT NULL,
    value            TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (telegram_user_id, key)
);

CREATE TABLE IF NOT EXISTS telegram_updates (
    update_id INTEGER PRIMARY KEY,
    seen_at   TEXT NOT NULL
);
"""


class TelegramStore:
    """Thread-safe wrapper around one SQLite connection.

    FastAPI-adjacent code runs on a threadpool and the notifier may run in the
    worker thread; a lock plus ``check_same_thread=False`` keeps one connection
    safe without a pool.
    """

    def __init__(self, path: str | Path = "backend/var/nairarail.db") -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            self.path, check_same_thread=False, timeout=5.0
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout = 5000")
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # ------------------------------------------------------------------ links
    def link(self, telegram_user_id: int, payer_wallet: str) -> None:
        """Create or replace the wallet linked to a Telegram user."""

        wallet = str(payer_wallet).strip()
        if not wallet:
            raise ValueError("payer_wallet must not be empty")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO telegram_links (telegram_user_id, payer_wallet, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    payer_wallet = excluded.payer_wallet,
                    created_at   = excluded.created_at
                """,
                (int(telegram_user_id), wallet, _utcnow()),
            )
            self._conn.commit()

    def get(self, telegram_user_id: int) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payer_wallet FROM telegram_links WHERE telegram_user_id = ?",
                (int(telegram_user_id),),
            ).fetchone()
        return str(row["payer_wallet"]) if row else None

    def unlink(self, telegram_user_id: int) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM telegram_links WHERE telegram_user_id = ?",
                (int(telegram_user_id),),
            )
            self._conn.execute(
                "DELETE FROM telegram_state WHERE telegram_user_id = ?",
                (int(telegram_user_id),),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    def find_by_wallet(self, payer_wallet: str) -> list[int]:
        """Every Telegram chat linked to a payer wallet (for notifications)."""

        with self._lock:
            rows = self._conn.execute(
                """
                SELECT telegram_user_id FROM telegram_links
                WHERE payer_wallet = ?
                ORDER BY created_at
                """,
                (str(payer_wallet).strip(),),
            ).fetchall()
        return [int(row["telegram_user_id"]) for row in rows]

    def all_links(self) -> dict[int, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT telegram_user_id, payer_wallet FROM telegram_links"
            ).fetchall()
        return {int(row["telegram_user_id"]): str(row["payer_wallet"]) for row in rows}

    # ------------------------------------------------------------------ state
    def set_state(self, telegram_user_id: int, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO telegram_state (telegram_user_id, key, value, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(telegram_user_id, key) DO UPDATE SET
                    value      = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (int(telegram_user_id), str(key), str(value), _utcnow()),
            )
            self._conn.commit()

    def get_state(self, telegram_user_id: int, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT value FROM telegram_state
                WHERE telegram_user_id = ? AND key = ?
                """,
                (int(telegram_user_id), str(key)),
            ).fetchone()
        return str(row["value"]) if row else None

    def clear_state(self, telegram_user_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM telegram_state WHERE telegram_user_id = ?",
                (int(telegram_user_id),),
            )
            self._conn.commit()

    def paused(self, telegram_user_id: int) -> bool:
        return self.get_state(telegram_user_id, "paused") == "1"

    # --------------------------------------------------------------- settings
    def notifications_enabled(self, telegram_user_id: int) -> bool:
        """Notifications default to on; the switch lives in ``telegram_state``."""

        return self.get_state(telegram_user_id, "notifications") != "0"

    def set_notifications(self, telegram_user_id: int, enabled: bool) -> bool:
        self.set_state(telegram_user_id, "notifications", "1" if enabled else "0")
        return bool(enabled)

    def toggle_notifications(self, telegram_user_id: int) -> bool:
        return self.set_notifications(
            telegram_user_id, not self.notifications_enabled(telegram_user_id)
        )

    def language(self, telegram_user_id: int) -> str:
        return self.get_state(telegram_user_id, "language") or "en"

    def set_language(self, telegram_user_id: int, language: str) -> str:
        value = str(language or "en").strip().lower()[:8] or "en"
        self.set_state(telegram_user_id, "language", value)
        return value

    # ---------------------------------------------------------------- updates
    def mark_update_seen(self, update_id: int) -> bool:
        """Persist an update id. Returns ``True`` the first time it is seen.

        Telegram retries a batch if the process dies before the next
        ``getUpdates`` call. Persisting the id closes the window where a
        confirmed payout could be replayed after a crash.
        """

        value = int(update_id)
        with self._lock:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO telegram_updates (update_id, seen_at) VALUES (?, ?)",
                (value, _utcnow()),
            )
            self._conn.commit()
            if cursor.rowcount and value % 1000 == 0:
                self._conn.execute(
                    "DELETE FROM telegram_updates WHERE update_id < ?",
                    (value - 10_000,),
                )
                self._conn.commit()
        return cursor.rowcount > 0

    # ------------------------------------------------------------------- misc
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "TelegramStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


__all__ = ["TelegramStore"]

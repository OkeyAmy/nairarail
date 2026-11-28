"""SQLite storage for chat conversations.

One table lives in the same ``NR_DB`` the rest of the backend uses. It is
created idempotently; nothing else is dropped or migrated:

    chat_messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id TEXT NOT NULL,
        payer           TEXT NOT NULL,
        role            TEXT NOT NULL,      -- 'user' | 'assistant'
        content         TEXT NOT NULL,
        action_json     TEXT,               -- JSON object or NULL
        created_at      TEXT NOT NULL       -- ISO-8601 UTC, ends in 'Z'
    )

The connection follows the same pattern as ``backend/link/store.py`` and
``backend/core/store.py``: one connection per store instance, opened with
``check_same_thread=False`` and guarded by an ``RLock``.

A conversation id is ``conv_`` plus 24 hex characters. Every read is scoped by
``payer`` so one payer can never read another payer's transcript. If a client
supplies an id that already belongs to a different payer, the write is refused
rather than silently merging two transcripts.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import DEFAULTS

ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
ROLES = frozenset({ROLE_USER, ROLE_ASSISTANT})

CONVERSATION_PREFIX = "conv_"
CONVERSATION_RE = re.compile(r"^conv_[A-Za-z0-9]{6,64}$")

MAX_CONTENT_CHARS = 4000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    payer           TEXT NOT NULL,
    role            TEXT NOT NULL,
    content         TEXT NOT NULL,
    action_json     TEXT,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_conversation
    ON chat_messages(conversation_id, id);

CREATE INDEX IF NOT EXISTS idx_chat_messages_payer
    ON chat_messages(payer, id);
"""


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def default_db_path() -> str:
    """``NR_DB`` from the environment, else the shared dev default."""

    value = (os.environ.get("NR_DB") or "").strip()
    return value or DEFAULTS["NR_DB"]


def new_conversation_id() -> str:
    return f"{CONVERSATION_PREFIX}{uuid.uuid4().hex[:24]}"


def valid_conversation_id(value: str) -> bool:
    return bool(CONVERSATION_RE.match(str(value or "").strip()))


@dataclass(frozen=True, slots=True)
class ChatMessage:
    conversation_id: str
    payer: str
    role: str
    content: str
    action: dict[str, Any] | None
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "content": self.content,
            "action": dict(self.action) if self.action is not None else None,
            "created_at": self.created_at,
        }


class ChatStoreError(ValueError):
    """A store-level refusal (bad role, wrong payer, empty content)."""


class ChatMessageStore:
    """Thread-safe wrapper around ``chat_messages`` in one SQLite database."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = str(path) if path is not None else default_db_path()
        self._lock = threading.RLock()
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout = 10000")
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # ------------------------------------------------------------ conversations
    def conversation_owner(self, conversation_id: str) -> str | None:
        """Return the payer that owns a conversation, or ``None`` if unknown."""

        with self._lock:
            row = self._conn.execute(
                "SELECT payer FROM chat_messages WHERE conversation_id = ? "
                "ORDER BY id ASC LIMIT 1",
                (str(conversation_id),),
            ).fetchone()
        return str(row["payer"]) if row else None

    # ------------------------------------------------------------------ writes
    def append(
        self,
        conversation_id: str,
        payer: str,
        role: str,
        content: str,
        action: dict[str, Any] | None = None,
        *,
        created_at: str | None = None,
    ) -> ChatMessage:
        conversation_id = str(conversation_id).strip()
        payer = str(payer).strip()
        role = str(role).strip()
        text = str(content)

        if not valid_conversation_id(conversation_id):
            raise ChatStoreError("invalid conversation_id")
        if not payer:
            raise ChatStoreError("payer is required")
        if role not in ROLES:
            raise ChatStoreError(f"unknown role: {role!r}")
        if not text.strip():
            raise ChatStoreError("content is required")
        if len(text) > MAX_CONTENT_CHARS:
            raise ChatStoreError("content is too long")
        if action is not None and not isinstance(action, dict):
            raise ChatStoreError("action must be a JSON object or None")

        stamp = created_at or utcnow_iso()
        payload = (
            json.dumps(action, separators=(",", ":"), sort_keys=True)
            if action is not None
            else None
        )

        with self._lock:
            owner = self._conn.execute(
                "SELECT payer FROM chat_messages WHERE conversation_id = ? LIMIT 1",
                (conversation_id,),
            ).fetchone()
            if owner is not None and str(owner["payer"]) != payer:
                raise ChatStoreError("conversation belongs to another payer")
            cursor = self._conn.execute(
                """
                INSERT INTO chat_messages (
                    conversation_id, payer, role, content, action_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (conversation_id, payer, role, text, payload, stamp),
            )
            self._conn.commit()
            row_id = int(cursor.lastrowid)

        return ChatMessage(
            conversation_id=conversation_id,
            payer=payer,
            role=role,
            content=text,
            action=dict(action) if action is not None else None,
            created_at=stamp,
        )

    # ------------------------------------------------------------------- reads
    def history(
        self,
        conversation_id: str,
        payer: str,
        *,
        limit: int = 50,
    ) -> list[ChatMessage]:
        """The last ``limit`` messages, oldest first, for this payer only."""

        conversation_id = str(conversation_id).strip()
        payer = str(payer).strip()
        count = max(1, int(limit))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM chat_messages
                    WHERE conversation_id = ? AND payer = ?
                    ORDER BY id DESC LIMIT ?
                ) ORDER BY id ASC
                """,
                (conversation_id, payer, count),
            ).fetchall()
        return [_message(row) for row in rows]

    def count(self, conversation_id: str | None = None) -> int:
        with self._lock:
            if conversation_id is None:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM chat_messages"
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM chat_messages WHERE conversation_id = ?",
                    (str(conversation_id),),
                ).fetchone()
        return int(row["n"]) if row else 0

    # -------------------------------------------------------------------- misc
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "ChatMessageStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _message(row: sqlite3.Row) -> ChatMessage:
    raw = row["action_json"]
    action: dict[str, Any] | None = None
    if raw:
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError):
            decoded = None
        if isinstance(decoded, dict):
            action = decoded
    return ChatMessage(
        conversation_id=str(row["conversation_id"]),
        payer=str(row["payer"]),
        role=str(row["role"]),
        content=str(row["content"]),
        action=action,
        created_at=str(row["created_at"]),
    )


__all__ = [
    "ChatMessage",
    "ChatMessageStore",
    "ChatStoreError",
    "CONVERSATION_PREFIX",
    "CONVERSATION_RE",
    "MAX_CONTENT_CHARS",
    "ROLES",
    "ROLE_ASSISTANT",
    "ROLE_USER",
    "default_db_path",
    "new_conversation_id",
    "utcnow_iso",
    "valid_conversation_id",
]

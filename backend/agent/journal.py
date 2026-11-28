"""Append-only agent journal (JSON Lines).

Every run writes exactly one line, whatever happened: paid, held, unknown,
model error or invalid tool. The journal is the agent's audit trail and is
deliberately independent of the SQLite API database: a broken API must not erase
the record of a decision.

Default path: ``backend/var/agent/journal.jsonl`` (runtime data, not source).
``NR_AGENT_JOURNAL`` overrides it. Writes use ``O_APPEND`` and are fsynced; a
partial line can be ignored by readers.

The module also creates a small ``.gitignore`` next to the journal the first
time it writes, so runtime decisions are never committed. It never touches any
file outside the journal directory.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_JOURNAL = _REPO_ROOT / "backend" / "var" / "agent" / "journal.jsonl"
_GITIGNORE = "# Agent runtime journal (generated)\n*\n!.gitignore\n"


def default_journal_path() -> Path:
    raw = os.environ.get("NR_AGENT_JOURNAL")
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_JOURNAL


def _prepare(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = path.parent / ".gitignore"
    if not ignore.exists():
        try:
            ignore.write_text(_GITIGNORE, encoding="utf-8")
        except OSError:
            # A read-only journal directory is a deployment problem, not a
            # reason to lose the decision; append() will report it.
            pass


def append(entry: Mapping[str, Any], *, path: str | os.PathLike[str] | None = None) -> str:
    """Append one decision as a single JSON line. Returns the resolved path."""
    target = Path(path).expanduser() if path is not None else default_journal_path()
    _prepare(target)
    payload = json.dumps(dict(entry), sort_keys=True, separators=(",", ":"), default=str)
    data = (payload + "\n").encode("utf-8")
    fd = os.open(
        target,
        os.O_APPEND | os.O_CREAT | os.O_WRONLY,
        0o600,
    )
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    return str(target)


def read(path: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """Read the journal, skipping a torn final line."""
    target = Path(path).expanduser() if path is not None else default_journal_path()
    if not target.exists():
        return []
    out: list[dict[str, Any]] = []
    with target.open("r", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if not text:
                continue
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                out.append(value)
    return out


def last(
    *, path: str | os.PathLike[str] | None = None, limit: int = 1
) -> list[dict[str, Any]]:
    entries = read(path)
    if limit <= 0:
        return []
    return entries[-limit:]


__all__ = ["DEFAULT_JOURNAL", "append", "default_journal_path", "last", "read"]

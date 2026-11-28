"""Time helpers — UTC, second precision, fixed-width ISO for SQL ordering."""

from __future__ import annotations

import time
from datetime import datetime, timezone


def now_epoch() -> int:
    return int(time.time())


def iso_from_epoch(epoch: int | float) -> str:
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).isoformat(
        timespec="seconds"
    )


def utcnow_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


def iso_seconds_ago(seconds: int) -> str:
    return iso_from_epoch(now_epoch() - seconds)


def parse_epoch(value: int | float | str | None, default: int | None = None) -> int | None:
    """Accept epoch ints and ISO-8601 strings; return epoch seconds."""

    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError("boolean is not a timestamp")
    if isinstance(value, (int, float)):
        return int(value)
    text = value.strip()
    if not text:
        return default
    if text.isdigit():
        return int(text)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


__all__ = [
    "iso_from_epoch",
    "iso_seconds_ago",
    "now_epoch",
    "parse_epoch",
    "utcnow_iso",
]

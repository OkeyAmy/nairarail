"""Structured JSON logging.

One line per event, no embedded newlines. The access log, the audit trail and
the service logs all share this shape::

    {"ts": "2026-11-28T12:00:00.000Z", "level": "INFO",
     "logger": "nairarail.access", "event": "http.request",
     "request_id": "req_...", "status": 200, ...}

Secrets never reach a log line. Callers pass wallets, ids and counts; tokens and
admin credentials are hashed or omitted before they get here.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, IO, Mapping

#: Attributes that ``logging`` itself puts on a record. An ``extra=`` key that
#: collides with one of these raises at log time, so they are filtered out.
_RESERVED: frozenset[str] = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)

_MAX_VALUE_CHARS = 2000


def _jsonable(value: Any) -> Any:
    """Best-effort conversion; logging must never raise on an odd value."""

    if value is None or isinstance(value, (bool, int, float, str)):
        if isinstance(value, str) and len(value) > _MAX_VALUE_CHARS:
            return value[:_MAX_VALUE_CHARS] + "…"
        return value
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    text = str(value)
    return text if len(text) <= _MAX_VALUE_CHARS else text[:_MAX_VALUE_CHARS] + "…"


def _timestamp(created: float) -> str:
    return (
        datetime.fromtimestamp(created, tz=timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class JsonFormatter(logging.Formatter):
    """Render a record as one compact JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": _timestamp(record.created),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            payload[key] = _jsonable(value)

        if record.exc_info:
            payload["error"] = self.formatException(record.exc_info)
        elif record.exc_text:
            payload["error"] = record.exc_text
        if record.stack_info:
            payload["stack"] = record.stack_info

        try:
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):  # pragma: no cover - _jsonable prevents this
            return json.dumps(
                {
                    "ts": payload["ts"],
                    "level": payload["level"],
                    "logger": payload["logger"],
                    "event": payload["event"],
                    "log_error": "unserializable payload",
                },
                separators=(",", ":"),
            )


def configure_logging(
    level: str | int = "INFO",
    *,
    stream: IO[str] | None = None,
    force: bool = False,
) -> logging.Logger:
    """Install the JSON handler on the ``nairarail`` root logger once.

    ``uvicorn`` and third-party loggers are left alone on purpose. The service
    emits its own lines through :func:`get_logger`.
    """

    logger = logging.getLogger("nairarail")
    if force or not logger.handlers:
        handler = logging.StreamHandler(stream or sys.stdout)
        handler.setFormatter(JsonFormatter())
        logger.handlers[:] = [handler]
        logger.propagate = False
    if isinstance(level, str):
        logger.setLevel(getattr(logging, level.strip().upper(), logging.INFO))
    else:
        logger.setLevel(level)
    return logger


def get_logger(name: str = "nairarail") -> logging.Logger:
    return logging.getLogger(name)


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    **fields: Any,
) -> None:
    """Log ``event`` with structured ``fields``. Never raises."""

    extra = {
        key: _jsonable(value)
        for key, value in fields.items()
        if key not in _RESERVED and not key.startswith("_")
    }
    try:
        logger.log(level, event, extra=extra)
    except Exception:  # pragma: no cover - defensive: logging must not break a request
        logging.getLogger("nairarail").error("log_event failed: %s", event)


__all__ = [
    "JsonFormatter",
    "configure_logging",
    "get_logger",
    "log_event",
]

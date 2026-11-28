"""JSON logging tests."""

from __future__ import annotations

import io
import json
import logging

from backend.ops.logging import JsonFormatter, configure_logging, get_logger, log_event


def _record(
    message: str = "http.request", level: int = logging.INFO
) -> logging.LogRecord:
    return logging.LogRecord(
        name="nairarail.access",
        level=level,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )


def test_formatter_emits_one_json_line():
    record = _record()
    record.__dict__["request_id"] = "req_12345678"
    record.__dict__["status"] = 200
    record.__dict__["duration_ms"] = 1.25
    record.__dict__["actor"] = "payer-wallet"

    line = JsonFormatter().format(record)

    assert "\n" not in line
    payload = json.loads(line)
    assert payload["event"] == "http.request"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "nairarail.access"
    assert payload["request_id"] == "req_12345678"
    assert payload["status"] == 200
    assert payload["duration_ms"] == 1.25
    assert payload["actor"] == "payer-wallet"
    assert payload["ts"].endswith("Z")


def test_formatter_is_defensive_with_odd_values():
    record = _record("odd")
    record.__dict__["payload"] = {"wallet": "abc", "blob": b"\x00\x01", "nested": [1, "x"]}
    record.__dict__["thing"] = object()

    payload = json.loads(JsonFormatter().format(record))

    assert payload["payload"]["wallet"] == "abc"
    assert payload["payload"]["blob"] == "<2 bytes>"
    assert isinstance(payload["thing"], str)


def test_configure_logging_is_idempotent_and_writes_json():
    buffer = io.StringIO()
    logger = configure_logging("DEBUG", stream=buffer, force=True)
    configure_logging("DEBUG", stream=buffer)

    assert len(logger.handlers) == 1
    log_event(logger, "test.event", answer=42, ok=True)
    line = buffer.getvalue().strip()

    assert line
    payload = json.loads(line)
    assert payload["event"] == "test.event"
    assert payload["answer"] == 42
    assert payload["ok"] is True

    # Leave the shared logger without handlers so other suites are unaffected.
    logger.handlers.clear()


def test_log_event_never_raises_on_reserved_keys():
    buffer = io.StringIO()
    logger = configure_logging("INFO", stream=buffer, force=True)

    log_event(logger, "reserved", message="clash", levelname="no", safe="yes")

    payload = json.loads(buffer.getvalue().strip())
    assert payload["event"] == "reserved"
    assert payload["safe"] == "yes"
    assert payload["level"] == "INFO"
    logger.handlers.clear()


def test_get_logger_uses_namespace():
    assert get_logger("nairarail.access").name == "nairarail.access"

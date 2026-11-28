"""Notification behaviour: log always, webhook best-effort, never raise."""

from __future__ import annotations

import json
import logging

from backend.worker.notify import Notifier, build_event, notify


def test_build_event_shape():
    event = build_event(
        "payout.held",
        severity="warning",
        payer="payer",
        schedule_id="sch_1",
        reason="RATE_TOO_LOW",
        detail="rate moved",
        data={"rate_micro": 1},
    )
    assert event["type"] == "payout.held"
    assert event["severity"] == "warning"
    assert event["payer"] == "payer"
    assert event["reason"] == "RATE_TOO_LOW"
    assert event["data"] == {"rate_micro": 1}
    assert event["at"].endswith("Z")


def test_unknown_severity_is_coerced():
    assert build_event("x", severity="shout")["severity"] == "info"


def test_logs_even_without_a_webhook(monkeypatch, caplog):
    monkeypatch.delenv("NR_WEBHOOK_URL", raising=False)
    notifier = Notifier(webhook_url=None)
    event = build_event("schedule.deferred", reason="DESK_INVENTORY")

    with caplog.at_level(logging.INFO, logger="nairarail.worker.notify"):
        delivered = notifier.notify(event)

    assert delivered is False
    assert any("worker.event" in record.message for record in caplog.records)
    logged = [r.message for r in caplog.records if "worker.event" in r.message][0]
    payload = json.loads(logged.split("worker.event ", 1)[1])
    assert payload["type"] == "schedule.deferred"


def test_posts_to_the_webhook(monkeypatch):
    monkeypatch.delenv("NR_WEBHOOK_URL", raising=False)
    calls = []

    def fake_post(url, payload, timeout):
        calls.append((url, payload, timeout))
        return {"ok": True, "status": 204}

    notifier = Notifier("https://hooks.example.test/nr", timeout=1.5, http_post=fake_post)
    event = build_event("payout.submitted", payer="payer")

    assert notifier.notify(event) is True
    assert calls == [("https://hooks.example.test/nr", event, 1.5)]


def test_webhook_failure_is_swallowed(monkeypatch):
    monkeypatch.delenv("NR_WEBHOOK_URL", raising=False)

    def boom(url, payload, timeout):
        raise ConnectionError("webhook down")

    notifier = Notifier("https://hooks.example.test/nr", http_post=boom)
    assert notifier.notify(build_event("payout.held")) is False


def test_webhook_rejection_returns_false(monkeypatch):
    monkeypatch.delenv("NR_WEBHOOK_URL", raising=False)
    notifier = Notifier(
        "https://hooks.example.test/nr",
        http_post=lambda url, payload, timeout: {"ok": False, "status": 500},
    )
    assert notifier.notify(build_event("payout.held")) is False


def test_env_webhook_is_picked_up(monkeypatch):
    monkeypatch.setenv("NR_WEBHOOK_URL", "https://env.example.test/hook")
    seen = []
    notifier = Notifier(http_post=lambda url, payload, timeout: seen.append(url) or {"ok": True})

    notifier.notify(build_event("payout.built"))

    assert seen == ["https://env.example.test/hook"]


def test_module_level_notify(monkeypatch, caplog):
    monkeypatch.delenv("NR_WEBHOOK_URL", raising=False)
    with caplog.at_level(logging.INFO, logger="nairarail.worker.notify"):
        assert notify(build_event("payout.held")) is False
    assert any("worker.event" in record.message for record in caplog.records)

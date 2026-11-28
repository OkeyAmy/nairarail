"""Notifications: always a structured log line, optionally an HTTP POST.

Events are JSON objects::

    {"type": "payout.held", "at": "2026-11-28T09:00:00Z", "severity": "warning",
     "payer": "...", "schedule_id": "...", "payout_id": null,
     "reason": "RATE_TOO_LOW", "detail": "...", "data": {...}}

Delivery never raises: a webhook that is down must not stop payouts from being
processed. The return value says whether the webhook accepted the event.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Callable

from .models import iso, utcnow

log = logging.getLogger("nairarail.worker.notify")

SEVERITIES = ("info", "warning", "critical")


def build_event(
    event_type: str,
    *,
    severity: str = "info",
    payer: str | None = None,
    schedule_id: str | None = None,
    payout_id: str | None = None,
    reason: str | None = None,
    detail: str | None = None,
    data: dict[str, Any] | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    if severity not in SEVERITIES:
        severity = "info"
    return {
        "type": event_type,
        "at": at or iso(utcnow()),
        "severity": severity,
        "payer": payer,
        "schedule_id": schedule_id,
        "payout_id": payout_id,
        "reason": reason,
        "detail": detail,
        "data": data or {},
    }


class Notifier:
    """Log every event; POST it when ``NR_WEBHOOK_URL`` (or ``webhook_url``) is set.

    ``http_post`` is injectable so tests never open a socket. It must accept
    ``(url, payload, timeout)`` and return a mapping with an ``ok`` key.
    """

    def __init__(
        self,
        webhook_url: str | None = None,
        *,
        timeout: float = 3.0,
        http_post: Callable[[str, dict[str, Any], float], Any] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.webhook_url = webhook_url or os.environ.get("NR_WEBHOOK_URL") or None
        self.timeout = timeout
        self._http_post = http_post
        self.log = logger or log

    def notify(self, event: dict[str, Any]) -> bool:
        rendered = json.dumps(event, sort_keys=True, default=str)
        self.log.info("worker.event %s", rendered)
        if not self.webhook_url:
            return False
        try:
            response = self._post(self.webhook_url, event, self.timeout)
        except Exception as exc:  # never let delivery break the run
            self.log.warning("webhook failed: %s", exc)
            return False
        ok = True
        if isinstance(response, dict):
            ok = bool(response.get("ok", True))
        if not ok:
            self.log.warning("webhook rejected event: %r", response)
        return ok

    def _post(self, url: str, payload: dict[str, Any], timeout: float) -> Any:
        if self._http_post is not None:
            return self._http_post(url, payload, timeout)
        import httpx  # lazy: the worker runs without httpx for log-only mode

        response = httpx.post(
            url,
            json=payload,
            timeout=timeout,
            headers={"content-type": "application/json", "user-agent": "nairarail-worker/0.1"},
        )
        return {"ok": 200 <= response.status_code < 300, "status": response.status_code}


def notify(event: dict[str, Any], *, webhook_url: str | None = None) -> bool:
    """Module-level convenience wrapper used by small scripts."""
    return Notifier(webhook_url=webhook_url).notify(event)

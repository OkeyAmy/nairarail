"""Middleware tests: request ids, rate limiting, idempotency and audit.

The apps here are intentionally tiny. They exercise the middleware without
importing B1's API, which is being built in parallel.
"""

from __future__ import annotations

import dataclasses
import hashlib

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend.ops.middleware import OpsMiddleware, OpsSettings, OpsStore


@pytest.fixture()
def ops(tmp_path):
    settings = OpsSettings(
        db_path=str(tmp_path / "ops.db"),
        rate_limit_rpm=60,
        idempotency_ttl_hours=1,
        idempotency_timeout_seconds=60,
        audit_max_rows=1000,
        max_body_bytes=4096,
        max_response_bytes=65536,
    )
    store = OpsStore(settings.db_path)
    yield settings, store
    store.close()


def build_app(settings: OpsSettings, store: OpsStore):
    app = FastAPI()
    calls = {"payouts": 0}

    @app.get("/echo")
    def echo(request: Request):
        return {"request_id": request.state.request_id}

    @app.post("/v1/payouts")
    def create_payout():
        calls["payouts"] += 1
        return {"payout": {"id": f"payout_{calls['payouts']}", "status": "quoted"}}

    @app.post("/v1/quotes")
    def create_quote():
        return {"quote": {"id": "quote_1"}}

    app.add_middleware(OpsMiddleware, store=store, settings=settings)
    app.state.ops_store = store
    return app, calls


# ------------------------------------------------------------------ request id
def test_request_id_is_generated_and_visible(ops, tmp_path):
    settings, store = ops
    app, _ = build_app(settings, store)
    with TestClient(app) as client:
        response = client.get("/echo")

    assert response.status_code == 200
    request_id = response.headers["x-request-id"]
    assert request_id.startswith("req_")
    assert response.json()["request_id"] == request_id


def test_request_id_is_echoed_when_safe(ops):
    settings, store = ops
    app, _ = build_app(settings, store)
    supplied = "client-req-12345678"
    with TestClient(app) as client:
        response = client.get("/echo", headers={"X-Request-Id": supplied})

    assert response.headers["x-request-id"] == supplied
    assert response.json()["request_id"] == supplied


def test_unsafe_request_id_is_replaced(ops):
    settings, store = ops
    app, _ = build_app(settings, store)
    with TestClient(app) as client:
        response = client.get("/echo", headers={"X-Request-Id": "short"})

    assert response.headers["x-request-id"] != "short"
    assert response.headers["x-request-id"].startswith("req_")


# ------------------------------------------------------------------ rate limit
def test_rate_limit_rejects_after_burst(ops):
    settings, store = ops
    limited = dataclasses.replace(settings, rate_limit_rpm=2)
    app, _ = build_app(limited, store)

    with TestClient(app) as client:
        first = client.get("/echo")
        second = client.get("/echo")
        third = client.get("/echo")

    assert first.status_code == 200
    assert second.status_code == 200
    assert third.status_code == 429
    assert third.json()["code"] == "RATE_LIMITED"
    assert int(third.headers["retry-after"]) >= 1
    assert third.headers["x-ratelimit-limit"] == "2"
    assert third.headers["x-request-id"].startswith("req_")


def test_rate_limit_exempts_health(ops):
    settings, store = ops
    limited = dataclasses.replace(settings, rate_limit_rpm=1)
    app, _ = build_app(limited, store)

    with TestClient(app) as client:
        for _ in range(5):
            response = client.get("/health")

    # A bare FastAPI app answers 404 for /health, but it must never be 429.
    assert response.status_code == 404


def test_rate_limit_is_per_token(ops):
    settings, store = ops
    limited = dataclasses.replace(settings, rate_limit_rpm=1)
    app, _ = build_app(limited, store)

    with TestClient(app) as client:
        assert client.get("/echo", headers={"Authorization": "Bearer one"}).status_code == 200
        assert client.get("/echo", headers={"Authorization": "Bearer two"}).status_code == 200
        assert client.get("/echo", headers={"Authorization": "Bearer one"}).status_code == 429


# ----------------------------------------------------------------- idempotency
def test_idempotency_replays_same_response(ops):
    settings, store = ops
    app, calls = build_app(settings, store)

    with TestClient(app) as client:
        first = client.post(
            "/v1/payouts",
            json={"quote_id": "quote_1"},
            headers={"Idempotency-Key": "payout-key-1"},
        )
        second = client.post(
            "/v1/payouts",
            json={"quote_id": "quote_1"},
            headers={"Idempotency-Key": "payout-key-1"},
        )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json()
    assert calls["payouts"] == 1
    assert "idempotency-replayed" not in first.headers
    assert second.headers["idempotency-replayed"] == "true"
    assert second.headers["x-request-id"] != first.headers["x-request-id"]

    rows = store.list_audit(action="money.payout.create")
    assert len(rows) == 2
    assert any(event.get("detail", {}).get("replayed") for event in rows)


def test_idempotency_new_key_is_a_new_payout(ops):
    settings, store = ops
    app, calls = build_app(settings, store)

    with TestClient(app) as client:
        first = client.post(
            "/v1/payouts",
            json={"quote_id": "quote_1"},
            headers={"Idempotency-Key": "key-a"},
        )
        second = client.post(
            "/v1/payouts",
            json={"quote_id": "quote_1"},
            headers={"Idempotency-Key": "key-b"},
        )

    assert first.json() != second.json()
    assert calls["payouts"] == 2


def test_idempotency_key_reuse_with_different_body_is_refused(ops):
    settings, store = ops
    app, calls = build_app(settings, store)

    with TestClient(app) as client:
        first = client.post(
            "/v1/payouts",
            content=b'{"quote_id":"quote_1"}',
            headers={
                "Idempotency-Key": "key-conflict",
                "Content-Type": "application/json",
            },
        )
        second = client.post(
            "/v1/payouts",
            content=b'{"quote_id":"quote_2"}',
            headers={
                "Idempotency-Key": "key-conflict",
                "Content-Type": "application/json",
            },
        )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["code"] == "VALIDATION"
    assert calls["payouts"] == 1


def test_idempotency_in_progress_is_refused(ops):
    settings, store = ops
    app, calls = build_app(settings, store)

    body = b'{"quote_id":"quote_1"}'
    fingerprint = hashlib.sha256(b"POST\n/v1/payouts\n" + body).hexdigest()
    reserved = store.begin(
        "ip:testclient", "key-busy", "POST", "/v1/payouts", fingerprint
    )
    assert reserved["action"] == "proceed"

    with TestClient(app) as client:
        response = client.post(
            "/v1/payouts",
            content=body,
            headers={
                "Idempotency-Key": "key-busy",
                "Content-Type": "application/json",
            },
        )

    assert response.status_code == 409
    assert response.json()["code"] in {"UNKNOWN_OUTCOME", "VALIDATION"}
    assert calls["payouts"] == 0


def test_post_without_idempotency_key_is_not_deduplicated(ops):
    settings, store = ops
    app, calls = build_app(settings, store)

    with TestClient(app) as client:
        client.post("/v1/payouts", json={"quote_id": "quote_1"})
        client.post("/v1/payouts", json={"quote_id": "quote_1"})

    assert calls["payouts"] == 2


def test_invalid_idempotency_key_is_rejected(ops):
    settings, store = ops
    app, calls = build_app(settings, store)

    with TestClient(app) as client:
        response = client.post(
            "/v1/payouts",
            json={"quote_id": "quote_1"},
            headers={"Idempotency-Key": "bad\nkey"},
        )

    assert response.status_code in {400, 422}
    assert calls["payouts"] == 0


# ----------------------------------------------------------------------- audit
def test_audit_records_money_actions(ops):
    settings, store = ops
    app, _ = build_app(settings, store)

    with TestClient(app) as client:
        client.post("/v1/payouts", json={"quote_id": "quote_1"})
        client.post("/v1/quotes", json={})

    actions = {event["action"] for event in store.list_audit(limit=50)}
    assert "money.payout.create" in actions
    # Quotes are not money movement and are deliberately not audited.
    assert "money.quote.create" not in actions


def test_audit_records_admin_paths_even_when_unauthorised(ops):
    settings, store = ops
    app, _ = build_app(settings, store)

    with TestClient(app) as client:
        response = client.get("/v1/admin/health")

    assert response.status_code == 404  # no admin router in this test app
    events = store.list_audit(action="admin.health")
    assert events
    assert events[0]["status"] == 404
    assert events[0]["outcome"] == "error"


def test_audit_filters(ops):
    settings, store = ops
    app, _ = build_app(settings, store)

    with TestClient(app) as client:
        client.post("/v1/payouts", json={"quote_id": "quote_1"})

    assert len(store.list_audit(action="money.payout.create")) == 1
    assert store.list_audit(action="money.nope") == []
    assert store.count_audit() == 1

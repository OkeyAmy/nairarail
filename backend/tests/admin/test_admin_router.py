"""Admin router tests: auth, typed degradation, desk control and audit."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.admin.router import router as admin_router
from backend.config import Config
from backend.ops.middleware import OpsMiddleware, OpsSettings, OpsStore

TOKEN = "test-admin-token"
DESK_WALLET = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"


class FakeDesk:
    """The smallest desk B2 could export."""

    def __init__(self) -> None:
        self.paused = False

    def state(self) -> dict:
        return {
            "usdc": 5_000_000,
            "cngn": 7_000_000,
            "rate_micro": 1_400_000_000,
            "spread_bps": 200,
            "max_usdc": 5_000_000,
            "paused": self.paused,
            "updated_at": "2026-11-28T12:00:00Z",
        }

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False


@pytest.fixture()
def admin(tmp_path, monkeypatch):
    monkeypatch.setenv("NR_ADMIN_TOKEN", TOKEN)
    # Port 9 (discard) refuses instantly, so chain probes fail fast and offline.
    config = Config(chain_url="http://127.0.0.1:9", desk_wallet=DESK_WALLET)
    settings = OpsSettings(db_path=str(tmp_path / "ops.db"), rate_limit_rpm=0)
    store = OpsStore(settings.db_path)

    app = FastAPI()
    app.state.config = config
    app.include_router(admin_router)
    app.add_middleware(OpsMiddleware, store=store, settings=settings)
    app.state.ops_store = store

    with TestClient(app) as client:
        yield client, app, store
    store.close()


def _headers(token: str | None = TOKEN) -> dict[str, str]:
    return {"X-Admin-Token": token} if token is not None else {}


# ------------------------------------------------------------------------ auth
def test_admin_requires_token(admin):
    client, _, _ = admin

    missing = client.get("/v1/admin/health")
    wrong = client.get("/v1/admin/health", headers=_headers("wrong-token"))

    for response in (missing, wrong):
        assert response.status_code == 401
        body = response.json()
        assert body["ok"] is False
        assert body["code"] == "AUTH"
        assert "traceback" not in body["message"].lower()

    allowed = client.get("/v1/admin/health", headers=_headers())
    assert allowed.status_code == 200


def test_admin_without_configured_token_is_typed_503(admin, monkeypatch):
    client, _, _ = admin
    monkeypatch.delenv("NR_ADMIN_TOKEN", raising=False)

    response = client.get("/v1/admin/health", headers=_headers())

    assert response.status_code == 503
    assert response.json()["code"] == "AUTH"


def test_all_admin_endpoints_are_protected(admin):
    client, app, _ = admin
    app.state.desk = FakeDesk()

    calls = [
        ("get", "/v1/admin/health"),
        ("get", "/v1/admin/desk"),
        ("post", "/v1/admin/desk/pause"),
        ("post", "/v1/admin/desk/resume"),
        ("get", "/v1/admin/audit"),
    ]
    for method, path in calls:
        response = getattr(client, method)(path)
        assert response.status_code == 401, path


# ---------------------------------------------------------------------- health
def test_health_reports_service_chain_and_desk(admin):
    client, _, _ = admin

    response = client.get("/v1/admin/health", headers=_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["service"]["ok"] is True
    assert body["service"]["cluster"] == "devnet"
    assert body["chain"]["ok"] is False  # nothing listens on port 9
    assert body["desk"]["ok"] is False  # B2's desk is not importable here
    assert body["ok"] is False
    assert body["request_id"] == response.headers["x-request-id"]


# ------------------------------------------------------------------------- desk
def test_desk_and_control_are_typed_503_when_desk_missing(admin):
    client, _, _ = admin

    desk = client.get("/v1/admin/desk", headers=_headers())
    pause = client.post("/v1/admin/desk/pause", headers=_headers())
    resume = client.post("/v1/admin/desk/resume", headers=_headers())

    for response in (desk, pause, resume):
        assert response.status_code == 503
        body = response.json()
        assert body["ok"] is False
        assert body["code"] == "CHAIN_UNAVAILABLE"
        assert body["detail"]["component"] == "desk"


def test_desk_state_and_pause_resume_with_fake_desk(admin):
    client, app, _ = admin
    desk = FakeDesk()
    app.state.desk = desk

    state = client.get("/v1/admin/desk", headers=_headers())
    assert state.status_code == 200
    assert state.json()["source"] == "desk"
    assert state.json()["paused"] is False
    assert state.json()["desk"]["usdc"] == 5_000_000

    paused = client.post("/v1/admin/desk/pause", headers=_headers())
    assert paused.status_code == 200
    assert paused.json()["paused"] is True
    assert desk.paused is True

    resumed = client.post("/v1/admin/desk/resume", headers=_headers())
    assert resumed.status_code == 200
    assert resumed.json()["paused"] is False
    assert desk.paused is False


class _LazyPort:
    """Mirror of B1's LazyDeskPort: state is public, control lives inside."""

    def __init__(self, inner: FakeDesk) -> None:
        self._object = inner

    def state(self) -> dict:
        return self._object.state()


def test_pause_uses_the_shared_lazy_port_instance(admin):
    client, app, _ = admin
    inner = FakeDesk()
    app.state.desk = _LazyPort(inner)

    response = client.post("/v1/admin/desk/pause", headers=_headers())

    assert response.status_code == 200
    assert response.json()["paused"] is True
    # The same object the API quotes from was paused, not a second desk.
    assert inner.paused is True


# ------------------------------------------------------------------------ audit
def test_audit_records_denied_admin_attempts(admin):
    client, _, store = admin

    client.get("/v1/admin/health")  # no token -> 401

    response = client.get("/v1/admin/audit", headers=_headers())
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["count"] >= 1
    assert any(
        event["status"] == 401 and event["outcome"] == "denied"
        for event in body["events"]
    )
    assert store.count_audit() >= 1


def test_audit_records_admin_money_control(admin):
    client, app, _ = admin
    app.state.desk = FakeDesk()

    pause = client.post("/v1/admin/desk/pause", headers=_headers())
    assert pause.status_code == 200

    response = client.get(
        "/v1/admin/audit",
        params={"action": "admin.desk.pause"},
        headers=_headers(),
    )
    assert response.status_code == 200
    events = response.json()["events"]
    assert len(events) == 1
    assert events[0]["actor"] == "admin"
    assert events[0]["actor_type"] == "admin"
    assert events[0]["status"] == 200
    assert events[0]["outcome"] == "ok"


def test_audit_rejects_when_store_missing(admin):
    client, app, _ = admin
    app.state.ops_store = None

    response = client.get("/v1/admin/audit", headers=_headers())

    assert response.status_code == 503
    assert response.json()["code"] == "CHAIN_UNAVAILABLE"


def test_audit_limit_is_bounded(admin):
    client, _, _ = admin

    response = client.get(
        "/v1/admin/audit", params={"limit": 9999}, headers=_headers()
    )

    assert response.status_code == 422

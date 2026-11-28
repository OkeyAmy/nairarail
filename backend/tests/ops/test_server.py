"""Server composition tests: middleware + admin mount + degraded fallback."""

from __future__ import annotations

import sys

from fastapi.testclient import TestClient

from backend.ops.middleware import OpsSettings, OpsStore


def test_load_api_app_falls_back_when_b1_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("NR_DB", str(tmp_path / "nr.db"))
    monkeypatch.setitem(sys.modules, "backend.api.app", None)

    import backend.server as server

    app = server._load_api_app()

    assert getattr(app.state, "degraded_api", False) is True


def test_degraded_server_still_serves_admin_and_typed_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("NR_ADMIN_TOKEN", "server-test-token")
    monkeypatch.setenv("NR_CHAIN_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("NR_DB", str(tmp_path / "nr.db"))

    import backend.server as server

    settings = OpsSettings(db_path=str(tmp_path / "ops.db"), rate_limit_rpm=0)
    store = OpsStore(settings.db_path)
    app = server.create_app(
        api_app=server._fallback_app(), ops_store=store, ops_settings=settings
    )

    try:
        with TestClient(app) as client:
            health = client.get("/health")
            admin = client.get(
                "/v1/admin/health", headers={"X-Admin-Token": "server-test-token"}
            )
            missing = client.get("/v1/payouts")

        assert health.status_code == 503
        assert health.json()["code"] == "CHAIN_UNAVAILABLE"

        # The admin router is mounted before the catch-all, so it still works.
        assert admin.status_code == 200
        assert admin.json()["service"]["ok"] is True

        assert missing.status_code == 503
        assert missing.json()["code"] == "CHAIN_UNAVAILABLE"
        assert missing.headers["x-request-id"].startswith("req_")
    finally:
        store.close()

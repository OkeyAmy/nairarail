"""Public live-rate surface: no auth, provenance, fail closed."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.errors import CHAIN_UNAVAILABLE, NairaError


def test_rate_is_public_and_has_provenance(client, desk):
    response = client.get("/v1/rate")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["ok"] is True
    assert body["rate_micro"] == desk.rate_micro
    assert body["rate_out_micro"] == desk.rate_out_micro
    assert body["source"] == "fake"
    assert body["stale"] is False
    assert body["spread_bps"] == 200
    assert body["at"] is not None
    assert body["expires_at"] is not None
    assert body["desk"] == desk.config.desk_wallet


def test_rate_reports_a_live_source_not_the_fallback(client, desk):
    desk.rate_source = "jupiter"
    desk.rate_at = int(time.time())
    response = client.get("/v1/rate")
    assert response.status_code == 200, response.text
    assert response.json()["source"] == "jupiter"


def test_rate_without_a_rate_is_unavailable(client, desk):
    desk.rate_micro = 0
    desk.rate_out_micro = 0
    response = client.get("/v1/rate")
    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == "RATE_UNAVAILABLE"
    # Never fall back to the configured 1,400.
    assert "rate_micro" not in body


def test_stale_rate_is_unavailable(client, desk):
    desk.rate_stale = True
    response = client.get("/v1/rate")
    assert response.status_code == 503
    assert response.json()["code"] == "RATE_UNAVAILABLE"


def test_rate_older_than_max_is_unavailable(client, desk, config):
    desk.rate_at = int(time.time()) - (config.rate_max_stale_s + 10)
    response = client.get("/v1/rate")
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "RATE_UNAVAILABLE"
    assert body["detail"]["max_stale_s"] == config.rate_max_stale_s


def test_desk_state_failure_maps_to_rate_unavailable(client, desk):
    desk.state_error = NairaError(CHAIN_UNAVAILABLE, "desk is offline")
    response = client.get("/v1/rate")
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "RATE_UNAVAILABLE"
    assert "desk is offline" not in response.text


def test_paused_desk_maps_to_rate_unavailable(client, desk):
    desk.paused = True
    response = client.get("/v1/rate")
    assert response.status_code == 503
    assert response.json()["code"] == "RATE_UNAVAILABLE"


def test_config_labels_the_fallback_and_leaks_no_secrets(
    config, store, desk, chain
):
    secret = "rate-endpoint-secret-token"
    cfg = config.with_overrides(bot_internal_token=secret)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)
    with TestClient(app) as client:
        config_body = client.get("/v1/config").json()
        rate = client.get("/v1/rate")
        rate_body = rate.json()

    assert config_body["rate_fallback_micro"] == 1_400_000_000
    assert "rate_micro" not in config_body
    assert secret not in str(config_body)
    assert secret not in rate.text
    assert "bot_internal_token" not in rate_body
    assert "test_payer_keypair" not in rate_body

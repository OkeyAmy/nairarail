"""Metrics counters and the opt-in dev console page."""

from __future__ import annotations


def test_metrics_counts(client):
    response = client.get("/v1/metrics")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["available"] is True
    assert body["payees"] == 2
    assert body["quotes"] == 3
    assert body["receipts"] == 3
    assert body["payouts"]["total"] == 4
    assert body["payouts"]["by_status"] == {"settled": 2, "failed": 1, "held": 1}
    # Volume counts settled payouts only: 5 + 1 USDC, 7000 + 1400 cNGN.
    assert body["volume_usdc_base"] == 6_000_000
    assert body["volume_usdc"] == "6"
    assert body["volume_cngn_base"] == 8_400_000_000
    assert body["volume_cngn"] == "8,400"
    assert body["cluster"] == "devnet"
    assert isinstance(body["dev_mode"], bool)
    assert body["db"].endswith("nairarail.db")


def test_metrics_missing_database(client, monkeypatch, tmp_path):
    monkeypatch.setenv("NR_DB", str(tmp_path / "absent.db"))
    response = client.get("/v1/metrics")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["available"] is False
    assert body["payees"] == 0
    assert body["quotes"] == 0
    assert body["payouts"] == {"total": 0, "by_status": {}}
    assert body["receipts"] == 0
    assert body["volume_usdc_base"] == 0
    assert "database not found" in body["detail"]


def test_console_is_404_when_dev_auth_is_off(client):
    response = client.get("/console")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "local dev harness" in response.text
    assert "NR_ALLOW_DEV_AUTH=1" in response.text
    # The harness page itself must not be served.
    assert 'id="pay-form"' not in response.text
    assert "X-Dev-Payer" not in response.text


def test_console_is_404_when_dev_auth_is_zero(client, monkeypatch):
    monkeypatch.setenv("NR_ALLOW_DEV_AUTH", "0")
    assert client.get("/console").status_code == 404


def test_console_trailing_slash_is_gated_too(client):
    assert client.get("/console/").status_code == 404


def test_console_returns_plain_html_when_enabled(client, dev_console):
    response = client.get("/console")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    html = response.text
    assert 'id="pay-form"' in html
    assert 'id="payee-name"' in html
    assert 'id="payee-wallet"' in html
    assert 'id="amount"' in html
    assert 'id="btn-pay"' in html
    assert 'id="btn-verify"' in html
    assert "/v1/payees" in html
    assert "/v1/quotes" in html
    assert "/v1/payouts" in html
    assert "/v1/receipts/" in html
    assert "auto_submit" in html
    assert "X-Dev-Payer" in html
    # No external assets or build output.
    assert "<script src=" not in html
    assert "<link rel=" not in html


def test_console_labels_dev_harness_and_test_funds(client, dev_console):
    html = client.get("/console").text
    assert "dev harness" in html.lower()
    assert "test funds" in html.lower()
    assert "devnet only" in html.lower()
    assert "not a product" in html.lower()
    assert 'id="status"' in html


def test_console_payer_is_fixed_and_read_only(client, dev_console):
    html = client.get("/console").text
    assert f'data-test-payer="{dev_console}"' in html
    assert f'id="payer-label">{dev_console}<' in html
    # No payer input and no client-side payer override.
    assert 'id="payer"' not in html
    assert "localStorage" not in html
    assert "URLSearchParams" not in html
    assert "cannot be changed from this page" in html


def test_console_payer_ignores_query_string(client, dev_console):
    html = client.get("/console?payer=9xQeWvG816bUx9EPfK1Wm5cM8h7E3JcM7J9bJcM8h7E3").text
    assert dev_console in html
    assert "9xQeWvG816bUx9EPfK1Wm5cM8h7E3JcM7J9bJcM8h7E3" not in html


def test_console_rejects_invalid_test_payer_config(client, monkeypatch):
    monkeypatch.setenv("NR_ALLOW_DEV_AUTH", "1")
    monkeypatch.setenv("NR_TEST_PAYER", "not-a-wallet")
    html = client.get("/console").text
    # Falls back to the known devnet test payer instead of injecting the value.
    assert "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3" in html
    assert "not-a-wallet" not in html


def test_public_metrics_alias(client):
    response = client.get("/v1/public/metrics")
    assert response.status_code == 200
    assert response.json()["payees"] == 2


def test_packages_export_router_for_the_api_factory():
    from fastapi import APIRouter

    import backend.console
    import backend.public

    assert isinstance(backend.public.router, APIRouter)
    assert isinstance(backend.console.router, APIRouter)

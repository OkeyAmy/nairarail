"""B5's public router owns /v1/metrics; B1 must not shadow it."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fakes import PAYER, dev_headers, make_payee, make_quote, make_rule

from backend.api.app import create_app


def test_public_metrics_route_is_owned_by_b5(
    client, config, store, desk, chain, monkeypatch
):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"], amount=5_000_000)
    payout = client.post(
        "/v1/payouts",
        json={"quote_id": quote["id"], "auto_submit": True},
        headers=dev_headers(PAYER),
    )
    assert payout.status_code == 200, payout.text

    # B5 reads NR_DB directly; point it at this test's temp database.
    monkeypatch.setenv("NR_DB", str(config.db))

    app = create_app(
        config, store=store, desk=desk, chain=chain, mount_optional=True
    )
    if "backend.public" in app.state.optional_router_errors:
        pytest.skip(f"B5 public router not importable: {app.state.optional_router_errors}")

    with TestClient(app) as public_client:
        metrics = public_client.get("/v1/metrics")
        assert metrics.status_code == 200, metrics.text
        body = metrics.json()

        # B5's shape, not B1's old {"counters": ...} envelope.
        assert "counters" not in body
        assert body["ok"] is True
        assert body["available"] is True
        assert body["payees"] == 1
        assert body["quotes"] == 1
        assert body["payouts"]["total"] == 1
        assert body["payouts"]["by_status"]["settled"] == 1
        assert body["receipts"] == 1
        assert body["volume_usdc_base"] == 5_000_000
        assert body["volume_cngn_base"] == 7_000_000_000

        alias = public_client.get("/v1/public/metrics")
        assert alias.status_code == 200, alias.text
        alias_body = alias.json()
        assert alias_body["payees"] == body["payees"]
        assert alias_body["payouts"] == body["payouts"]

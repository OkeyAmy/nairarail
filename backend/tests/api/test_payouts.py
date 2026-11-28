"""Payout build, auto-submit, submit, batch, receipts and failure states."""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from fakes import (
    OTHER_PAYER,
    PAYEE_WALLET,
    PAYER,
    PAYER_KEY,
    dev_headers,
    make_payee,
    make_quote,
    make_rule,
)

from backend.api.app import create_app
from backend.core.auth import b58encode
from backend.core.ports import LazyDeskPort


def _payout(client, quote_id: str, *, auto_submit: bool = False, payer: str = PAYER):
    return client.post(
        "/v1/payouts",
        json={"quote_id": quote_id, "auto_submit": auto_submit},
        headers=dev_headers(payer),
    )


def test_build_payout_returns_unsigned_tx(client):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"], amount=5_000_000)

    response = _payout(client, quote["id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["payout"]["status"] == "built"
    assert body["payout"]["amount_in_usdc"] == 5_000_000
    assert body["payout"]["amount_out_cngn"] == 7_000_000_000
    assert body["payout"]["quote_id"] == quote["id"]
    assert body["unsigned_tx"] == f"unsigned-{quote['id']}"
    assert body["receipt"] is None

    # A quote is single-use.
    again = _payout(client, quote["id"])
    assert again.status_code == 400
    assert again.json()["code"] == "VALIDATION"


def test_auto_submit_settles_and_returns_receipt(client, chain):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"])
    response = _payout(client, quote["id"], auto_submit=True)
    assert response.status_code == 200, response.text
    body = response.json()

    payout = body["payout"]
    receipt = body["receipt"]
    assert payout["status"] == "settled"
    assert payout["txid"].startswith("chain_")
    assert payout["receipt_id"] == receipt["id"]
    assert receipt["payout_id"] == payout["id"]
    assert receipt["verified"] is True
    assert receipt["slot"] == 99
    assert len(receipt["legs"]) == 2
    assert receipt["memo_hash"] == hashlib.sha256(
        receipt["memo"].encode()
    ).hexdigest()
    assert chain.submits and chain.submits[0]["sign_payer"] is True

    fetched = client.get(
        f"/v1/receipts/{receipt['id']}", headers=dev_headers(PAYER)
    )
    assert fetched.status_code == 200
    assert fetched.json()["txid"] == payout["txid"]

    listed = client.get("/v1/payouts", headers=dev_headers(PAYER))
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [payout["id"]]

    one = client.get(
        f"/v1/payouts/{payout['id']}", headers=dev_headers(PAYER)
    )
    assert one.status_code == 200
    assert one.json()["status"] == "settled"


def test_submit_a_signed_transaction(client, desk):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"])
    built = _payout(client, quote["id"]).json()["payout"]

    response = client.post(
        f"/v1/payouts/{built['id']}/submit",
        json={"signed_tx": "payer-signed-base64"},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["payout"]["status"] == "settled"
    assert body["receipt"]["payout_id"] == built["id"]
    assert desk.submits == ["payer-signed-base64"]

    # Retrying an already-settled payout is idempotent, not a second submit.
    repeat = client.post(
        f"/v1/payouts/{built['id']}/submit",
        json={"signed_tx": "payer-signed-base64"},
        headers=dev_headers(PAYER),
    )
    assert repeat.status_code == 200
    assert repeat.json()["receipt"]["id"] == body["receipt"]["id"]
    assert len(desk.submits) == 1


def test_payer_can_fetch_the_transaction_waiting_to_be_signed(client):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"], amount=5_000_000)
    built = _payout(client, quote["id"]).json()["payout"]

    response = client.get(
        f"/v1/payouts/{built['id']}/transaction", headers=dev_headers(PAYER)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["payout"]["id"] == built["id"]
    assert body["unsigned_tx"] == f"unsigned-{quote['id']}"

    # Only the payer who built it may read the transaction.
    other = client.get(
        f"/v1/payouts/{built['id']}/transaction", headers=dev_headers(OTHER_PAYER)
    )
    assert other.status_code == 404


def test_transaction_endpoint_refuses_a_settled_payout(client, desk):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"])
    built = _payout(client, quote["id"]).json()["payout"]

    submit = client.post(
        f"/v1/payouts/{built['id']}/submit",
        json={"signed_tx": "payer-signed-base64"},
        headers=dev_headers(PAYER),
    )
    assert submit.status_code == 200, submit.text

    response = client.get(
        f"/v1/payouts/{built['id']}/transaction", headers=dev_headers(PAYER)
    )
    assert response.status_code == 409
    assert response.json()["code"] == "VALIDATION"


def test_batch_builds_every_leg(client):
    payee = make_payee(client)
    make_rule(client)
    first = make_quote(client, payee["id"], amount=2_000_000)
    second = make_quote(client, payee["id"], amount=3_000_000)

    response = client.post(
        "/v1/payouts/batch",
        json={"quote_ids": [first["id"], second["id"]]},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["batch_id"].startswith("batch_")
    assert len(body["payouts"]) == 2
    assert all(row["status"] == "built" for row in body["payouts"])
    assert len(body["unsigned_txs"]) == 2
    assert all(tx for tx in body["unsigned_txs"])


def test_batch_rejects_duplicate_quote_ids(client):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"], amount=1_000_000)
    response = client.post(
        "/v1/payouts/batch",
        json={"quote_ids": [quote["id"], quote["id"]]},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_approval_threshold_holds_without_building(client):
    payee = make_payee(client)
    make_rule(client, approval_threshold_usdc=1_000_000)

    quote = make_quote(client, payee["id"], amount=5_000_000)
    response = _payout(client, quote["id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["payout"]["status"] == "held"
    assert body["payout"]["error_code"] == "APPROVAL_REQUIRED"
    assert body["unsigned_tx"] is None
    assert body["receipt"] is None


def test_expired_quote_is_rejected(client, store):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"])
    store.quotes.set_expires_at(quote["id"], 1)

    response = _payout(client, quote["id"])
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "QUOTE_EXPIRED"
    assert store.quotes.get(quote["id"]).status == "expired"


def test_unknown_outcome_is_never_retried(client, chain):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"])
    chain.unknown_on_submit = True

    response = _payout(client, quote["id"], auto_submit=True)
    assert response.status_code == 409
    assert response.json()["code"] == "UNKNOWN_OUTCOME"

    listed = client.get("/v1/payouts", headers=dev_headers(PAYER)).json()
    assert len(listed) == 1
    payout = listed[0]
    assert payout["status"] == "unknown"
    assert payout["txid"] is None

    retry = client.post(
        f"/v1/payouts/{payout['id']}/submit",
        json={"signed_tx": "whatever"},
        headers=dev_headers(PAYER),
    )
    assert retry.status_code == 409
    assert retry.json()["code"] == "UNKNOWN_OUTCOME"


def test_simulation_failure_creates_no_payout(client, desk):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"])
    desk.simulation_fails = True

    response = _payout(client, quote["id"])
    assert response.status_code == 422
    assert response.json()["code"] == "SIMULATION_FAILED"
    assert client.get("/v1/payouts", headers=dev_headers(PAYER)).json() == []


def test_auto_submit_requires_dev_auth(client, config, store, desk, chain):
    cfg = config.with_overrides(allow_dev_auth=False)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)
    with TestClient(app, client=("127.0.0.1", 51234)) as other:
        challenge = other.post("/v1/auth/nonce", json={"wallet": PAYER}).json()
        signature = b58encode(PAYER_KEY.sign(challenge["message"].encode()).signature)
        token = other.post(
            "/v1/auth/verify",
            json={
                "wallet": PAYER,
                "signature": signature,
                "nonce": challenge["nonce"],
            },
        ).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}

        payee = other.post(
            "/v1/payees",
            json={"name": "Ada", "wallet": PAYEE_WALLET},
            headers=auth,
        )
        assert payee.status_code == 200, payee.text
        rule = other.post(
            "/v1/rules",
            json={
                "per_payout_cap_usdc": 5_000_000,
                "weekly_cap_usdc": 20_000_000,
            },
            headers=auth,
        )
        assert rule.status_code == 200, rule.text
        quote = other.post(
            "/v1/quotes",
            json={"payee_id": payee.json()["id"], "amount_in_usdc": 1_000_000},
            headers=auth,
        )
        assert quote.status_code == 200, quote.text

        response = other.post(
            "/v1/payouts",
            json={"quote_id": quote.json()["id"], "auto_submit": True},
            headers=auth,
        )
    assert response.status_code == 403
    assert response.json()["code"] == "DEV_AUTH_DISABLED"


def test_payout_isolated_per_payer(client):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"])
    built = _payout(client, quote["id"]).json()["payout"]

    response = client.get(
        f"/v1/payouts/{built['id']}", headers=dev_headers(OTHER_PAYER)
    )
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_lazy_desk_port_auto_submit_uses_b2_mapping(
    config, store, chain, monkeypatch
):
    """B2's DeskService.build rejects non-Mapping quotes; auto-submit must pass."""

    monkeypatch.setenv("NR_AGENT_MODE", "payer")
    for key in ("NR_MANDATE", "NR_AGENT_KEYPAIR", "NR_VAULT_TOKEN", "NR_TRACKER", "NR_ATTESTATION", "NR_OWNER"):
        monkeypatch.delenv(key, raising=False)

    try:
        from backend.desk.service import DeskService
    except Exception as exc:  # pragma: no cover - B2 is present in this build
        pytest.skip(f"B2 desk service not importable: {exc}")

    cfg = config.with_overrides(rate_source="fixed")
    port = LazyDeskPort(cfg)
    # Bind the real B2 desk to our fake chain, keeping the test offline.
    port._object = DeskService(chain, cfg)

    app = create_app(cfg, store=store, desk=port, chain=chain, mount_optional=False)
    with TestClient(app, client=("127.0.0.1", 51234)) as b2_client:
        payee = make_payee(b2_client)
        make_rule(b2_client)
        quote = make_quote(b2_client, payee["id"], amount=1_000_000)
        response = b2_client.post(
            "/v1/payouts",
            json={"quote_id": quote["id"], "auto_submit": True},
            headers=dev_headers(PAYER),
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["payout"]["status"] == "settled"
        assert body["receipt"]["payout_id"] == body["payout"]["id"]
        assert body["unsigned_tx"]
        assert chain.submits and chain.submits[-1]["sign_payer"] is True

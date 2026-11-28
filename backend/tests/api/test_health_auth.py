"""Health, config and auth endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient

from fakes import OTHER_PAYER, PAYER, PAYER_KEY, dev_headers

from backend.api.app import create_app
from backend.core.auth import b58encode


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["cluster"] == "devnet"
    assert "version" in body


def test_config_shape(client):
    response = client.get("/v1/config")
    assert response.status_code == 200
    body = response.json()
    assert body["cluster"] == "devnet"
    assert body["usdc_mint"].startswith("4zMM")
    assert body["cngn_mint"].startswith("HfJW")
    assert body["desk"]
    assert body["dev_mode"] is True
    assert body["mints"]["usdc"] == body["usdc_mint"]

def test_auth_requires_a_header(client):
    response = client.get("/v1/payees")
    assert response.status_code == 401
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == "AUTH"


def test_nonce_sign_verify_then_bearer(client):
    nonce_response = client.post("/v1/auth/nonce", json={"wallet": PAYER})
    assert nonce_response.status_code == 200
    challenge = nonce_response.json()
    assert challenge["nonce"]
    assert PAYER in challenge["message"]
    assert challenge["expires_at"] > 0

    signature = b58encode(PAYER_KEY.sign(challenge["message"].encode()).signature)
    verified = client.post(
        "/v1/auth/verify",
        json={
            "wallet": PAYER,
            "signature": signature,
            "nonce": challenge["nonce"],
        },
    )
    assert verified.status_code == 200, verified.text
    body = verified.json()
    assert body["payer"] == PAYER
    token = body["token"]
    assert token

    authorised = client.get(
        "/v1/payees", headers={"Authorization": f"Bearer {token}"}
    )
    assert authorised.status_code == 200
    assert authorised.json() == []

    # A nonce is single-use.
    replay = client.post(
        "/v1/auth/verify",
        json={
            "wallet": PAYER,
            "signature": signature,
            "nonce": challenge["nonce"],
        },
    )
    assert replay.status_code == 401
    assert replay.json()["code"] == "AUTH"


def test_bad_signature_does_not_burn_nonce(client):
    challenge = client.post("/v1/auth/nonce", json={"wallet": PAYER}).json()
    wrong_signature = b58encode(
        PAYER_KEY.sign(b"some other message").signature
    )
    bad = client.post(
        "/v1/auth/verify",
        json={
            "wallet": PAYER,
            "signature": wrong_signature,
            "nonce": challenge["nonce"],
        },
    )
    assert bad.status_code == 401
    assert bad.json()["code"] == "AUTH"

    good_signature = b58encode(PAYER_KEY.sign(challenge["message"].encode()).signature)
    good = client.post(
        "/v1/auth/verify",
        json={
            "wallet": PAYER,
            "signature": good_signature,
            "nonce": challenge["nonce"],
        },
    )
    assert good.status_code == 200, good.text


def test_nonce_is_bound_to_wallet(client):
    challenge = client.post("/v1/auth/nonce", json={"wallet": PAYER}).json()
    signature = b58encode(PAYER_KEY.sign(challenge["message"].encode()).signature)
    response = client.post(
        "/v1/auth/verify",
        json={
            "wallet": OTHER_PAYER,
            "signature": signature,
            "nonce": challenge["nonce"],
        },
    )
    assert response.status_code == 401
    assert response.json()["code"] == "AUTH"


def test_invalid_wallet_is_validation_error(client):
    response = client.post("/v1/auth/nonce", json={"wallet": "not-a-wallet"})
    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == "VALIDATION"
    assert isinstance(body["detail"], list)


def test_dev_header_is_rejected_without_allow_flag(config, store, desk, chain):
    cfg = config.with_overrides(allow_dev_auth=False)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)
    with TestClient(app, client=("127.0.0.1", 51234)) as client:
        response = client.get("/v1/payees", headers=dev_headers(PAYER))
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH"


def test_bearer_and_dev_header_are_both_accepted(client):
    assert client.get("/v1/payees", headers=dev_headers(PAYER)).status_code == 200

    challenge = client.post("/v1/auth/nonce", json={"wallet": PAYER}).json()
    signature = b58encode(PAYER_KEY.sign(challenge["message"].encode()).signature)
    token = client.post(
        "/v1/auth/verify",
        json={
            "wallet": PAYER,
            "signature": signature,
            "nonce": challenge["nonce"],
        },
    ).json()["token"]

    response = client.get(
        "/v1/payees", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200


def test_balances_is_self_only_even_in_dev(client):
    response = client.get("/v1/balances", headers=dev_headers(PAYER))
    assert response.status_code == 200
    body = response.json()
    assert body["usdc"] > 0
    assert body["cngn"] > 0

    # A typed wallet is not an authorization to read someone else's balance.
    impersonation = client.get(
        "/v1/balances", params={"wallet": OTHER_PAYER}, headers=dev_headers(PAYER)
    )
    assert impersonation.status_code == 403
    assert impersonation.json()["code"] == "AUTH"

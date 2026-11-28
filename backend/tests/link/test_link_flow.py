"""End-to-end route tests for the wallet link flow (TestClient, no network)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.link import install
from backend.link.service import CODE_ALPHABET, build_message
from link_helpers import (
    BOT_TOKEN,
    PUBLIC_URL,
    USER_ID,
    create_code,
    link_message,
    new_keypair,
    verify_payload,
)


# --------------------------------------------------------------------- creation
def test_create_code_requires_the_bot_token(client, bot_headers):
    missing = client.post("/v1/link/code", json={"telegram_user_id": USER_ID})
    assert missing.status_code == 401
    assert missing.json()["code"] == "AUTH"

    wrong = client.post(
        "/v1/link/code",
        json={"telegram_user_id": USER_ID},
        headers={"X-Bot-Token": "not-the-token"},
    )
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "AUTH"

    ok = client.post(
        "/v1/link/code", json={"telegram_user_id": USER_ID}, headers=bot_headers
    )
    assert ok.status_code == 200
    assert BOT_TOKEN not in ok.text


def test_unconfigured_server_token_refuses_instead_of_matching_empty(store, clock):
    application = FastAPI()
    install(application, store=store, bot_token="", public_url=PUBLIC_URL, clock=clock)
    client = TestClient(application)

    response = client.post(
        "/v1/link/code",
        json={"telegram_user_id": USER_ID},
        headers={"X-Bot-Token": ""},
    )
    assert response.status_code == 503
    assert response.json()["code"] == "NOT_CONFIGURED"


def test_create_code_shape_and_url(client, bot_headers, clock):
    body = create_code(client, bot_headers)
    assert 6 <= len(body["code"]) <= 8
    assert set(body["code"]) <= set(CODE_ALPHABET)
    assert body["url"] == PUBLIC_URL + "/link?code=" + body["code"]
    assert body["expires_at"] == clock.value + 600
    assert body["expires_in"] == 600


@pytest.mark.parametrize("bad", [0, -1, "abc", True, 1.5, None, [], {}])
def test_create_code_rejects_bad_user_ids(client, bot_headers, bad):
    response = client.post(
        "/v1/link/code", json={"telegram_user_id": bad}, headers=bot_headers
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_create_code_requires_the_field(client, bot_headers):
    response = client.post("/v1/link/code", json={}, headers=bot_headers)
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_create_code_accepts_numeric_string(client, bot_headers):
    response = client.post(
        "/v1/link/code", json={"telegram_user_id": "12345"}, headers=bot_headers
    )
    assert response.status_code == 200


def test_generated_codes_are_distinct(client, bot_headers):
    codes = {create_code(client, bot_headers)["code"] for _ in range(25)}
    assert len(codes) == 25


# ----------------------------------------------------------------------- status
def test_status_of_fresh_code(client, bot_headers):
    body = create_code(client, bot_headers)
    response = client.get("/v1/link/status", params={"code": body["code"]})
    assert response.status_code == 200
    status = response.json()
    assert status == {
        "linked": False,
        "wallet": None,
        "expired": False,
        "used": False,
    }
    assert "telegram_user_id" not in status


def test_status_unknown_and_invalid_codes(client):
    unknown = client.get("/v1/link/status", params={"code": "ZZZZZZZZ"})
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "NOT_FOUND"

    invalid = client.get("/v1/link/status", params={"code": "nope!"})
    assert invalid.status_code == 400
    assert invalid.json()["code"] == "VALIDATION"


def test_status_reports_expiry(client, bot_headers, clock):
    body = create_code(client, bot_headers)
    clock.advance(601)
    status = client.get("/v1/link/status", params={"code": body["code"]}).json()
    assert status["expired"] is True
    assert status["linked"] is False


# ----------------------------------------------------------------------- verify
def test_verify_success_binds_wallet(client, store, bot_headers, keypair):
    body = create_code(client, bot_headers)
    payload = verify_payload(body["code"], keypair)

    response = client.post("/v1/link/verify", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["ok"] is True
    assert result["wallet"] == keypair.wallet
    assert result["telegram_user_id"] == USER_ID

    assert store.wallet_for(USER_ID) == keypair.wallet
    status = client.get("/v1/link/status", params={"code": body["code"]}).json()
    assert status["linked"] is True
    assert status["wallet"] == keypair.wallet
    assert status["used"] is True


def test_verify_replay_is_rejected(client, bot_headers, keypair):
    body = create_code(client, bot_headers)
    payload = verify_payload(body["code"], keypair)
    assert client.post("/v1/link/verify", json=payload).status_code == 200

    replay = client.post("/v1/link/verify", json=payload)
    assert replay.status_code == 409
    assert replay.json()["code"] == "CODE_USED"


def test_bad_signature_does_not_consume_the_code(client, store, bot_headers, keypair):
    body = create_code(client, bot_headers)
    attacker = new_keypair()
    # Same wallet in the message, signed by a different key.
    message = link_message(body["code"], keypair.wallet)
    bad = client.post(
        "/v1/link/verify",
        json={
            "code": body["code"],
            "wallet": keypair.wallet,
            "message": message,
            "signature": attacker.signature(message),
        },
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == "BAD_SIGNATURE"
    assert store.wallet_for(USER_ID) is None

    good = client.post("/v1/link/verify", json=verify_payload(body["code"], keypair))
    assert good.status_code == 200


def test_wallet_mismatch_is_rejected(client, bot_headers, keypair):
    body = create_code(client, bot_headers)
    other = new_keypair()
    message = link_message(body["code"], other.wallet)
    response = client.post(
        "/v1/link/verify",
        json={
            "code": body["code"],
            "wallet": keypair.wallet,
            "message": message,
            "signature": other.signature(message),
        },
    )
    assert response.status_code == 400
    assert response.json()["code"] == "WALLET_MISMATCH"

    # The code survived and the real wallet can still use it.
    assert client.post(
        "/v1/link/verify", json=verify_payload(body["code"], keypair)
    ).status_code == 200


def test_fresh_code_can_replace_an_existing_link(client, store, bot_headers, keypair):
    first = create_code(client, bot_headers)
    assert client.post(
        "/v1/link/verify", json=verify_payload(first["code"], keypair)
    ).status_code == 200

    second = create_code(client, bot_headers)
    status = client.get("/v1/link/status", params={"code": second["code"]}).json()
    assert status == {
        "linked": True,
        "wallet": keypair.wallet,
        "expired": False,
        "used": False,
    }

    replacement = new_keypair()
    response = client.post(
        "/v1/link/verify", json=verify_payload(second["code"], replacement)
    )
    assert response.status_code == 200
    assert store.wallet_for(USER_ID) == replacement.wallet


def test_expired_code_cannot_be_verified(client, bot_headers, keypair, clock):
    body = create_code(client, bot_headers)
    payload = verify_payload(body["code"], keypair)
    clock.advance(601)

    response = client.post("/v1/link/verify", json=payload)
    assert response.status_code == 410
    assert response.json()["code"] == "CODE_EXPIRED"


def test_unknown_code_cannot_be_verified(client, keypair):
    payload = verify_payload("ZZZZZZZZ", keypair)
    response = client.post("/v1/link/verify", json=payload)
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_message_code_must_match(client, bot_headers, keypair):
    body = create_code(client, bot_headers)
    message = build_message("ZZZZZZZZ", keypair.wallet, "2026-01-01T00:00:00Z")
    response = client.post(
        "/v1/link/verify",
        json={
            "code": body["code"],
            "wallet": keypair.wallet,
            "message": message,
            "signature": keypair.signature(message),
        },
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


@pytest.mark.parametrize(
    "message",
    [
        "hello",
        "",
        "NairaRail link\nCode: ABC234XY\nWallet: nope",
        "NairaRail link\nCode: ABC234XY\nWallet: nope\nIssued: yesterday",
        "Other app\nCode: ABC234XY\nWallet: nope\nIssued: 2026-01-01T00:00:00Z",
    ],
)
def test_malformed_messages_are_rejected(client, bot_headers, keypair, message):
    body = create_code(client, bot_headers)
    response = client.post(
        "/v1/link/verify",
        json={
            "code": body["code"],
            "wallet": keypair.wallet,
            "message": message,
            "signature": keypair.signature(message),
        },
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"code": "ABC234XY"},
        {"code": "ABC234XY", "wallet": "x"},
        {"code": "ABC234XY", "wallet": "x", "message": "m"},
    ],
)
def test_verify_requires_all_fields(client, body):
    response = client.post("/v1/link/verify", json=body)
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_verify_accepts_a_base58_signature(client, bot_headers, keypair):
    body = create_code(client, bot_headers)
    payload = verify_payload(body["code"], keypair, encoding="base58")
    assert client.post("/v1/link/verify", json=payload).status_code == 200


def test_verify_rejects_a_bad_wallet_address(client, bot_headers):
    body = create_code(client, bot_headers)
    response = client.post(
        "/v1/link/verify",
        json={
            "code": body["code"],
            "wallet": "not-a-wallet",
            "message": "NairaRail link",
            "signature": "AAAA",
        },
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_verify_mirrors_into_telegram_links(tmp_path, clock, bot_headers, keypair):
    import sqlite3

    from backend.link.store import LinkStore

    path = tmp_path / "mirror.db"
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE telegram_links (
            telegram_user_id INTEGER PRIMARY KEY,
            payer_wallet     TEXT NOT NULL,
            created_at       TEXT NOT NULL
        )
        """
    )
    connection.commit()
    connection.close()

    store = LinkStore(path)
    try:
        application = FastAPI()
        install(
            application,
            store=store,
            bot_token=BOT_TOKEN,
            public_url=PUBLIC_URL,
            clock=clock,
        )
        client = TestClient(application)
        body = create_code(client, bot_headers)
        response = client.post(
            "/v1/link/verify", json=verify_payload(body["code"], keypair)
        )
        assert response.status_code == 200
        assert store.telegram_wallet_for(USER_ID) == keypair.wallet
    finally:
        store.close()


# ------------------------------------------------------------------------- page
def test_link_page_renders(client, bot_headers):
    body = create_code(client, bot_headers)
    response = client.get("/link", params={"code": body["code"]})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")

    html = response.text
    assert body["code"] in html
    assert PUBLIC_URL in html
    assert "window.phantom" in html
    assert "window.solflare" in html
    assert "/v1/link/status" in html
    assert "/v1/link/verify" in html
    assert "Return to Telegram" in html
    assert "No wallet detected" not in html  # rendered by JS only

    # No build step, no external assets, no token leak.
    assert "<script src=" not in html
    assert "<link rel=" not in html
    assert BOT_TOKEN not in html

    assert response.headers["x-frame-options"] == "DENY"
    assert "connect-src" in response.headers["content-security-policy"]


def test_link_page_is_mobile_first(client, bot_headers):
    body = create_code(client, bot_headers)
    html = client.get("/link", params={"code": body["code"]}).text
    assert 'name="viewport"' in html
    assert "width=device-width" in html
    assert "safe-area-inset" in html


def test_link_page_rejects_missing_or_bad_codes(client):
    for params in ({}, {"code": ""}, {"code": "bad!"}, {"code": "abc"}):
        response = client.get("/link", params=params)
        assert response.status_code == 400
        assert response.headers["content-type"].startswith("text/html")
        assert "Link not valid" in response.text


def test_install_is_idempotent(store, clock):
    application = FastAPI()
    first = install(application, store=store, bot_token=BOT_TOKEN, clock=clock)
    second = install(application, store=store, bot_token=BOT_TOKEN, clock=clock)
    assert first is second
    assert application.state.link_mounted is True

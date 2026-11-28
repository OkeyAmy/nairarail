"""Auth hardening: dev headers are local-only, bot calls need a linked wallet."""

from __future__ import annotations

from fastapi.testclient import TestClient

from fakes import (
    OTHER_PAYER,
    PAYEE_WALLET,
    PAYER,
    PAYER_KEY,
    dev_headers,
)

from backend.api.app import create_app
from backend.core.auth import b58encode

BOT_TOKEN = "test-bot-token-not-a-real-secret"


def _bearer(client, *, key=PAYER_KEY, wallet=PAYER) -> str:
    challenge = client.post("/v1/auth/nonce", json={"wallet": wallet}).json()
    signature = b58encode(key.sign(challenge["message"].encode()).signature)
    response = client.post(
        "/v1/auth/verify",
        json={
            "wallet": wallet,
            "signature": signature,
            "nonce": challenge["nonce"],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _bearer_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _bot_headers(*, token: str = BOT_TOKEN, telegram_user: str = "424242", payer: str = PAYER):
    return {
        "X-Bot-Token": token,
        "X-Telegram-User": telegram_user,
        "X-Payer": payer,
    }


def _add_wallet_link(store, *, telegram_user: int = 424242, wallet: str = PAYER, table: str = "wallet_links"):
    if table == "wallet_links":
        store.execute(
            "CREATE TABLE IF NOT EXISTS wallet_links ("
            "telegram_user_id INTEGER PRIMARY KEY, wallet TEXT NOT NULL, "
            "created_at TEXT NOT NULL)"
        )
        store.execute(
            "INSERT OR REPLACE INTO wallet_links VALUES (?, ?, ?)",
            (telegram_user, wallet, "2026-01-01T00:00:00Z"),
        )
        return
    store.execute(
        "CREATE TABLE IF NOT EXISTS telegram_links ("
        "telegram_user_id INTEGER PRIMARY KEY, payer_wallet TEXT NOT NULL, "
        "created_at TEXT NOT NULL)"
    )
    store.execute(
        "INSERT OR REPLACE INTO telegram_links VALUES (?, ?, ?)",
        (telegram_user, wallet, "2026-01-01T00:00:00Z"),
    )


def _create_payee_with_token(client, token: str, wallet: str = PAYEE_WALLET) -> dict:
    response = client.post(
        "/v1/payees",
        json={"name": "Ada", "wallet": wallet},
        headers=_bearer_headers(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _create_rule_with_token(client, token: str) -> dict:
    response = client.post(
        "/v1/rules",
        json={
            "per_payout_cap_usdc": 5_000_000,
            "weekly_cap_usdc": 20_000_000,
        },
        headers=_bearer_headers(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _create_quote_with_token(client, token: str, payee_id: str) -> dict:
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee_id, "amount_in_usdc": 1_000_000},
        headers=_bearer_headers(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_dev_auth_disabled_by_default(config, store, desk, chain):
    cfg = config.with_overrides(dev_mode=False, allow_dev_auth=False)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)
    with TestClient(app, client=("127.0.0.1", 51234)) as client:
        response = client.get("/v1/payees", headers=dev_headers(PAYER))
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH"


def test_dev_auth_requires_allow_flag(config, store, desk, chain):
    cfg = config.with_overrides(dev_mode=True, allow_dev_auth=False)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)
    with TestClient(app, client=("127.0.0.1", 51234)) as client:
        response = client.get("/v1/payees", headers=dev_headers(PAYER))
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH"


def test_dev_auth_requires_loopback(config, store, desk, chain):
    cfg = config.with_overrides(dev_mode=True, allow_dev_auth=True)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)
    # Default TestClient peer is "testclient", not loopback.
    with TestClient(app) as client:
        response = client.get("/v1/payees", headers=dev_headers(PAYER))
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH"


def test_dev_auth_works_only_on_loopback(client):
    response = client.get("/v1/payees", headers=dev_headers(PAYER))
    assert response.status_code == 200


def test_dev_auth_rejects_proxied_requests(client):
    headers = {**dev_headers(PAYER), "X-Forwarded-For": "203.0.113.9"}
    response = client.get("/v1/payees", headers=headers)
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH"


def test_bot_auth_with_linked_wallet(config, store, desk, chain):
    cfg = config.with_overrides(bot_internal_token=BOT_TOKEN)
    _add_wallet_link(store, telegram_user=424242, wallet=PAYER)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)

    with TestClient(app) as client:
        response = client.get("/v1/payees", headers=_bot_headers())
        assert response.status_code == 200, response.text

        created = client.post(
            "/v1/payees",
            json={"name": "Ada", "wallet": PAYEE_WALLET},
            headers=_bot_headers(),
        )
        assert created.status_code == 200, created.text
        listed = client.get("/v1/payees", headers=_bot_headers()).json()
        assert [row["id"] for row in listed] == [created.json()["id"]]

        # A bot session cannot read another payer's wallet either.
        impersonation = client.get(
            "/v1/balances",
            params={"wallet": OTHER_PAYER},
            headers=_bot_headers(),
        )
        assert impersonation.status_code == 403
        assert impersonation.json()["code"] == "AUTH"


def test_bot_auth_uses_telegram_links_fallback(config, store, desk, chain):
    cfg = config.with_overrides(bot_internal_token=BOT_TOKEN)
    _add_wallet_link(
        store, telegram_user=424242, wallet=PAYER, table="telegram_links"
    )
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)

    with TestClient(app) as client:
        response = client.get("/v1/payees", headers=_bot_headers())
    assert response.status_code == 200, response.text


def test_bot_auth_rejects_missing_link(config, store, desk, chain):
    cfg = config.with_overrides(bot_internal_token=BOT_TOKEN)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)

    with TestClient(app) as client:
        response = client.get("/v1/payees", headers=_bot_headers())
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH"


def test_bot_auth_rejects_wrong_token(config, store, desk, chain):
    cfg = config.with_overrides(bot_internal_token=BOT_TOKEN)
    _add_wallet_link(store, telegram_user=424242, wallet=PAYER)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)

    with TestClient(app) as client:
        response = client.get(
            "/v1/payees", headers=_bot_headers(token="wrong-token")
        )
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH"
    assert "wrong-token" not in response.text


def test_bot_auth_rejects_wallet_link_mismatch(config, store, desk, chain):
    cfg = config.with_overrides(bot_internal_token=BOT_TOKEN)
    _add_wallet_link(store, telegram_user=424242, wallet=OTHER_PAYER)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)

    with TestClient(app) as client:
        response = client.get(
            "/v1/payees", headers=_bot_headers(payer=PAYER)
        )
    assert response.status_code == 403
    assert response.json()["code"] == "AUTH"


def test_auto_submit_refused_without_allow_flag(config, store, desk, chain):
    cfg = config.with_overrides(dev_mode=True, allow_dev_auth=False)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)
    with TestClient(app, client=("127.0.0.1", 51234)) as client:
        token = _bearer(client)
        payee = _create_payee_with_token(client, token)
        _create_rule_with_token(client, token)
        quote = _create_quote_with_token(client, token, payee["id"])
        response = client.post(
            "/v1/payouts",
            json={"quote_id": quote["id"], "auto_submit": True},
            headers=_bearer_headers(token),
        )
    assert response.status_code == 403
    assert response.json()["code"] == "DEV_AUTH_DISABLED"


def test_auto_submit_refused_from_non_loopback(config, store, desk, chain):
    cfg = config.with_overrides(dev_mode=True, allow_dev_auth=True)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)
    # No ``client=`` override: the peer is "testclient", not loopback.
    with TestClient(app) as client:
        token = _bearer(client)
        payee = _create_payee_with_token(client, token)
        _create_rule_with_token(client, token)
        quote = _create_quote_with_token(client, token, payee["id"])
        response = client.post(
            "/v1/payouts",
            json={"quote_id": quote["id"], "auto_submit": True},
            headers=_bearer_headers(token),
        )
    assert response.status_code == 403
    assert response.json()["code"] == "DEV_AUTH_DISABLED"
    assert response.json()["detail"]["loopback"] is False


def test_bearer_flow_still_works_without_dev(config, store, desk, chain):
    cfg = config.with_overrides(dev_mode=False, allow_dev_auth=False)
    app = create_app(cfg, store=store, desk=desk, chain=chain, mount_optional=False)
    with TestClient(app, client=("127.0.0.1", 51234)) as client:
        token = _bearer(client)
        response = client.get("/v1/payees", headers=_bearer_headers(token))
    assert response.status_code == 200

"""Payee CRUD and quote validation/error cases."""

from __future__ import annotations

from fakes import (
    OTHER_PAYER,
    PAYEE_WALLET,
    PAYER,
    RECIPIENT_WALLET,
    dev_headers,
    make_payee,
    make_quote,
)


def test_create_and_list_payees(client):
    payee = make_payee(client)
    assert payee["name"] == "Ada"
    assert payee["wallet"] == PAYEE_WALLET
    assert payee["allowlisted"] is True
    assert payee["id"].startswith("payee_")

    listed = client.get("/v1/payees", headers=dev_headers(PAYER))
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [payee["id"]]

    # A different payer does not see it.
    other = client.get("/v1/payees", headers=dev_headers(OTHER_PAYER))
    assert other.status_code == 200
    assert other.json() == []


def test_duplicate_payee_wallet_is_rejected(client):
    make_payee(client)
    response = client.post(
        "/v1/payees",
        json={"name": "Ada again", "wallet": PAYEE_WALLET},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "VALIDATION"
    assert body["detail"]["payee_id"]


def test_invalid_payee_wallet_is_rejected(client):
    response = client.post(
        "/v1/payees",
        json={"name": "Nobody", "wallet": "0OIl-not-base58"},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION"


def test_payee_name_cannot_be_blank(client):
    response = client.post(
        "/v1/payees",
        json={"name": "", "wallet": PAYEE_WALLET},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION"


def test_quote_math_is_integer_base_units(client):
    payee = make_payee(client)
    quote = make_quote(client, payee["id"], amount=5_000_000)

    assert quote["amount_in_usdc"] == 5_000_000
    assert quote["rate_micro"] == 1_400_000_000
    assert quote["amount_out_cngn"] == 7_000_000_000
    assert quote["min_out_cngn"] == 6_965_000_000
    assert quote["fee_usdc"] == 100_000
    assert quote["spread_bps"] == 200
    assert quote["status"] == "live"
    assert quote["expires_at"] > 1_700_000_000
    assert quote["desk"]


def test_quote_unknown_payee_is_not_found(client):
    response = client.post(
        "/v1/quotes",
        json={"payee_id": "payee_missing", "amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_quote_for_another_payers_payee_is_not_found(client):
    payee = make_payee(client)
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 1_000_000},
        headers=dev_headers(OTHER_PAYER),
    )
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_quote_over_per_payout_cap(client):
    payee = make_payee(client)
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 6_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "OVER_CAP"
    assert body["detail"]["cap_type"] == "per_payout"


def test_quote_amount_must_be_integer_not_float(client):
    payee = make_payee(client)
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 1.5},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION"


def test_desk_paused_maps_to_typed_error(client, desk):
    payee = make_payee(client)
    desk.paused = True
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 503
    assert response.json()["code"] == "DESK_PAUSED"


def test_quote_rate_comes_from_desk_not_config(client, desk):
    payee = make_payee(client)
    desk.rate_micro = 1_500_000_000

    quote = make_quote(client, payee["id"], amount=1_000_000)
    assert quote["rate_micro"] == 1_500_000_000
    assert quote["amount_out_cngn"] == 1_500_000_000

    state = client.get("/v1/desk/state", headers=dev_headers(PAYER)).json()
    assert state["rate_micro"] == 1_500_000_000


def test_desk_without_rate_is_rate_unavailable(client, desk):
    payee = make_payee(client)
    # A desk adapter that quotes an amount but forgets the rate.
    desk.quote = lambda amount: {"amount_out_cngn": 1_000_000}
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == "RATE_UNAVAILABLE"


def test_b2_quote_shape_is_normalized(client, desk, config):
    payee = make_payee(client)
    desk.quote = lambda amount: {
        "amount_in_usdc": amount,
        "rate_micro": 1_400_000_000,
        "rate_out_micro": 1_372_000_000,
        "amount_out_cngn": 6_860_000_000,
        "min_out_cngn": 6_825_700_000,
        "fee_usdc": 100_000,
        "spread_bps": 200,
        "expires_at": 4_000_000_000,  # rate-source expiry
        "expires_at_epoch": 1_900_000_000,  # firm quote window
        "desk": config.desk_wallet,
    }
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 5_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 200, response.text
    quote = response.json()
    assert quote["rate_micro"] == 1_400_000_000
    assert quote["rate_out_micro"] == 1_372_000_000
    assert quote["amount_out_cngn"] == 6_860_000_000
    # The firm quote window wins over the rate expiry.
    assert quote["expires_at"] == 1_900_000_000


def test_rule_minimum_rate_blocks_quote(client):
    payee = make_payee(client)
    rule = client.post(
        "/v1/rules",
        json={"min_rate_micro": 1_500_000_000},
        headers=dev_headers(PAYER),
    )
    assert rule.status_code == 200, rule.text

    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "RATE_TOO_LOW"
    assert body["detail"]["rate_micro"] == 1_400_000_000


def test_allowlist_blocks_payee_not_on_rule(client):
    first = make_payee(client, wallet=RECIPIENT_WALLET, name="First")
    second = make_payee(
        client, wallet=PAYEE_WALLET, name="Second"
    )
    rule = client.post(
        "/v1/rules",
        json={"payee_allowlist": [first["id"]]},
        headers=dev_headers(PAYER),
    )
    assert rule.status_code == 200, rule.text

    response = client.post(
        "/v1/quotes",
        json={"payee_id": second["id"], "amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "PAYEE_NOT_ALLOWED"
    assert body["detail"]["payee_id"] == second["id"]


def test_payee_with_allowlisted_false_is_refused(client):
    payee = make_payee(client, allowlisted=False)
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 403
    assert response.json()["code"] == "PAYEE_NOT_ALLOWED"

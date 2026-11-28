"""Rules versions, weekly caps, desk endpoints and the error envelope."""

from __future__ import annotations

from fakes import (
    PAYER,
    RECIPIENT_WALLET,
    dev_headers,
    make_payee,
    make_quote,
    make_rule,
)


def test_rule_requires_explicit_caps_and_versions(client):
    missing = client.post("/v1/rules", json={}, headers=dev_headers(PAYER))
    assert missing.status_code == 400
    body = missing.json()
    assert body["code"] == "VALIDATION"
    assert set(body["detail"]["fields"]) == {
        "per_payout_cap_usdc",
        "weekly_cap_usdc",
    }

    first = client.post(
        "/v1/rules",
        json={"per_payout_cap_usdc": 5_000_000, "weekly_cap_usdc": 20_000_000},
        headers=dev_headers(PAYER),
    )
    assert first.status_code == 200, first.text
    rule_one = first.json()
    assert rule_one["version"] == 1
    assert rule_one["payer"] == PAYER
    assert rule_one["per_payout_cap_usdc"] == 5_000_000
    assert rule_one["weekly_cap_usdc"] == 20_000_000
    assert rule_one["active"] is True

    second = client.post(
        "/v1/rules",
        json={
            "per_payout_cap_usdc": 2_000_000,
            "weekly_cap_usdc": 10_000_000,
            "approval_threshold_usdc": 1_000_000,
        },
        headers=dev_headers(PAYER),
    )
    assert second.status_code == 200, second.text
    rule_two = second.json()
    assert rule_two["version"] == 2
    assert rule_two["per_payout_cap_usdc"] == 2_000_000
    assert rule_two["weekly_cap_usdc"] == 10_000_000

    listed = client.get("/v1/rules", headers=dev_headers(PAYER)).json()
    assert [row["version"] for row in listed] == [2, 1]
    assert [row["active"] for row in listed] == [True, False]


def test_rule_allowlist_must_reference_owned_payee(client):
    response = client.post(
        "/v1/rules",
        json={
            "per_payout_cap_usdc": 5_000_000,
            "weekly_cap_usdc": 20_000_000,
            "payee_allowlist": ["payee_missing"],
        },
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"
    assert response.json()["detail"]["payee_id"] == "payee_missing"


def test_rule_caps_must_be_ordered(client):
    response = client.post(
        "/v1/rules",
        json={"per_payout_cap_usdc": 4_000_000, "weekly_cap_usdc": 3_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_rule_above_platform_ceiling_is_rejected(client):
    response = client.post(
        "/v1/rules",
        json={"per_payout_cap_usdc": 6_000_000, "weekly_cap_usdc": 20_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "VALIDATION"
    assert body["detail"]["platform_ceiling_usdc"] == 5_000_000


def test_rule_expiry_must_be_future(client):
    response = client.post(
        "/v1/rules",
        json={
            "per_payout_cap_usdc": 5_000_000,
            "weekly_cap_usdc": 20_000_000,
            "expires_at": 1,
        },
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_quote_requires_an_active_rule(client):
    payee = make_payee(client)
    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "RULES_REQUIRED"
    assert body["message"] == "Create and sign your payout rules first."


def test_payout_requires_an_active_rule(client, store):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"], amount=1_000_000)
    store.rules.deactivate(PAYER)

    response = client.post(
        "/v1/payouts",
        json={"quote_id": quote["id"]},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "RULES_REQUIRED"


def test_explicit_rule_caps_are_used_not_config(client):
    payee = make_payee(client)
    make_rule(client, per_payout_cap_usdc=2_000_000, weekly_cap_usdc=10_000_000)

    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 3_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "OVER_CAP"
    assert body["detail"]["cap_usdc"] == 2_000_000


def test_config_labels_platform_ceilings(client):
    body = client.get("/v1/config").json()
    assert body["platform_max_payout_usdc"] == 5_000_000
    assert body["platform_weekly_cap_usdc"] == 20_000_000
    assert "max_payout_usdc" not in body
    assert "weekly_cap_usdc" not in body


def test_weekly_cap_counts_built_payouts(client):
    payee = make_payee(client)
    make_rule(client)
    for _ in range(4):
        quote = make_quote(client, payee["id"], amount=5_000_000)
        response = client.post(
            "/v1/payouts",
            json={"quote_id": quote["id"]},
            headers=dev_headers(PAYER),
        )
        assert response.status_code == 200, response.text

    fifth_quote = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 5_000_000},
        headers=dev_headers(PAYER),
    )
    assert fifth_quote.status_code == 422
    body = fifth_quote.json()
    assert body["code"] == "OVER_CAP"
    assert body["detail"]["cap_type"] == "weekly"
    assert body["detail"]["spent_usdc"] == 20_000_000


def test_desk_state_and_quote(client):
    state = client.get("/v1/desk/state", headers=dev_headers(PAYER))
    assert state.status_code == 200, state.text
    body = state.json()
    assert body["usdc"] > 0
    assert body["cngn"] > 0
    assert body["rate_micro"] == 1_400_000_000
    assert body["paused"] is False

    quote = client.post(
        "/v1/desk/quote",
        json={"amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert quote.status_code == 200, quote.text
    assert quote.json()["amount_out_cngn"] == 1_400_000_000
    assert quote.json()["payer"] == ""


def test_desk_fill_builds_through_chain(client, desk, chain):
    response = client.post(
        "/v1/desk/fill",
        json={
            "payer": PAYER,
            "recipient": RECIPIENT_WALLET,
            "usdc": 1_000_000,
            "cngn": 1_400_000_000,
            "nonce": 7,
        },
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unsigned_tx"].startswith("unsigned-chain-")
    assert chain.builds[0]["payer"] == PAYER
    assert chain.builds[0]["recipient"] == RECIPIENT_WALLET
    assert chain.builds[0]["nonce"] == 7
    # The fill rate comes from the desk state, not a constant in the API.
    assert chain.builds[0]["rate_micro"] == desk.rate_micro
    assert chain.builds[0]["rate_micro"] == 1_400_000_000


def test_unknown_route_uses_error_envelope(client):
    response = client.get("/v1/does-not-exist", headers=dev_headers(PAYER))
    assert response.status_code == 404
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == "NOT_FOUND"
    assert "Traceback" not in response.text


def test_validation_errors_do_not_echo_stack_traces(client):
    response = client.post("/v1/payees", json={}, headers=dev_headers(PAYER))
    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == "VALIDATION"
    assert isinstance(body["detail"], list)
    assert "Traceback" not in response.text


def test_missing_receipt_is_not_found(client):
    response = client.get("/v1/receipts/rc_missing", headers=dev_headers(PAYER))
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_unknown_payout_status_filter(client):
    response = client.get(
        "/v1/payouts",
        params={"status": "teleported"},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_new_integration_error_codes_are_mapped():
    from backend.core.errors import ERROR_CODES, ERROR_STATUS, NairaError

    assert "RATE_UNAVAILABLE" in ERROR_CODES
    assert "REDEMPTION_COMING_SOON" in ERROR_CODES
    assert "NOT_CONFIGURED" in ERROR_CODES
    assert ERROR_STATUS["RATE_UNAVAILABLE"] == 503
    assert ERROR_STATUS["REDEMPTION_COMING_SOON"] == 501
    assert ERROR_STATUS["NOT_CONFIGURED"] == 503

    assert NairaError("RATE_UNAVAILABLE", "no fresh rate").status == 503
    assert NairaError("REDEMPTION_COMING_SOON", "not yet").status == 501
    assert NairaError("NOT_CONFIGURED", "no merchant key").status == 503

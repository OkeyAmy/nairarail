"""Rule pause/resume lifecycle for the chat surface."""

from __future__ import annotations

from fakes import OTHER_PAYER, PAYER, dev_headers, make_payee, make_quote, make_rule


def _pause(client, payer: str = PAYER):
    return client.post("/v1/rules/pause", headers=dev_headers(payer))


def _resume(client, payer: str = PAYER):
    return client.post("/v1/rules/resume", headers=dev_headers(payer))


def test_pause_and_resume_success_without_changing_the_rule(client, store):
    rule = make_rule(client, signature="payer-signature")
    original_id = rule["id"]
    original_version = rule["version"]

    paused = _pause(client)
    assert paused.status_code == 200, paused.text
    paused_rule = paused.json()
    assert paused_rule["id"] == original_id
    assert paused_rule["version"] == original_version
    assert paused_rule["active"] is False
    assert paused_rule["per_payout_cap_usdc"] == rule["per_payout_cap_usdc"]
    assert paused_rule["weekly_cap_usdc"] == rule["weekly_cap_usdc"]
    assert paused_rule["signature"] == "payer-signature"
    assert store.rules.latest(PAYER) is None
    assert len(store.rules.list(PAYER)) == 1

    resumed = _resume(client)
    assert resumed.status_code == 200, resumed.text
    resumed_rule = resumed.json()
    assert resumed_rule["id"] == original_id
    assert resumed_rule["version"] == original_version
    assert resumed_rule["active"] is True
    assert resumed_rule["per_payout_cap_usdc"] == rule["per_payout_cap_usdc"]
    assert resumed_rule["weekly_cap_usdc"] == rule["weekly_cap_usdc"]
    assert resumed_rule["signature"] == "payer-signature"
    assert store.rules.latest(PAYER).id == original_id
    assert len(store.rules.list(PAYER)) == 1


def test_quote_is_refused_while_paused(client):
    payee = make_payee(client)
    make_rule(client)
    assert _pause(client).status_code == 200

    response = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "RULES_REQUIRED"

    assert _resume(client).status_code == 200
    allowed = client.post(
        "/v1/quotes",
        json={"payee_id": payee["id"], "amount_in_usdc": 1_000_000},
        headers=dev_headers(PAYER),
    )
    assert allowed.status_code == 200, allowed.text


def test_payout_is_refused_while_paused(client):
    payee = make_payee(client)
    make_rule(client)
    quote = make_quote(client, payee["id"], amount=1_000_000)
    assert _pause(client).status_code == 200

    response = client.post(
        "/v1/payouts",
        json={"quote_id": quote["id"]},
        headers=dev_headers(PAYER),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "RULES_REQUIRED"


def test_pause_without_a_rule_is_rules_required(client, store):
    response = _pause(client)
    assert response.status_code == 409
    assert response.json()["code"] == "RULES_REQUIRED"
    assert response.json()["message"] == "Create and sign your payout rules first."
    assert store.rules.list(PAYER) == []


def test_resume_without_a_rule_is_rules_required(client, store):
    response = _resume(client)
    assert response.status_code == 409
    assert response.json()["code"] == "RULES_REQUIRED"
    assert store.rules.list(PAYER) == []


def test_already_paused_is_rejected(client):
    rule = make_rule(client)
    first = _pause(client)
    second = _pause(client)
    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["code"] == "VALIDATION"
    assert second.json()["detail"]["rule_id"] == rule["id"]


def test_already_active_resume_is_rejected(client):
    rule = make_rule(client)
    response = _resume(client)
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "VALIDATION"
    assert body["detail"]["rule_id"] == rule["id"]


def test_pause_and_resume_require_auth(client):
    pause = client.post("/v1/rules/pause")
    resume = client.post("/v1/rules/resume")
    assert pause.status_code == 401
    assert pause.json()["code"] == "AUTH"
    assert resume.status_code == 401
    assert resume.json()["code"] == "AUTH"


def test_pause_is_scoped_to_the_authenticated_payer(client, store):
    make_rule(client)
    other = client.post("/v1/rules/pause", headers=dev_headers(OTHER_PAYER))
    assert other.status_code == 409
    assert other.json()["code"] == "RULES_REQUIRED"
    assert store.rules.latest(PAYER) is not None

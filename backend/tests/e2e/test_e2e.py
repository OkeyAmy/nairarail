"""E2E harness: request flow against fakes, skip vs fail, and the amount ceiling."""

from __future__ import annotations

import json

import httpx
import pytest

from backend.scripts import e2e
from backend.scripts.e2e import (
    FailRun,
    HttpClient,
    SkipRun,
    b58encode,
    decimal_to_base_units,
    main,
    run_flow,
    service_env,
    wallet_from_keypair,
)

PAYER = "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3"
RECIPIENT = "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv"


def handler_factory(state: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        state.setdefault("requests", []).append(
            (request.method, request.url.path, request.headers.get("x-dev-payer"))
        )
        path = request.url.path
        if path == "/v1/config":
            return httpx.Response(200, json={"cluster": "devnet", "dev_mode": True})
        if path == "/v1/balances":
            return httpx.Response(200, json={"usdc": state.get("usdc", 1_000_000), "cngn": 0})
        if path == "/v1/payees":
            return httpx.Response(200, json={"payee": {"id": "payee_1", "wallet": RECIPIENT}})
        if path == "/v1/rules":
            return httpx.Response(
                200,
                json={
                    "rule": {
                        "id": "rule_1",
                        "payer": PAYER,
                        "per_payout_cap_usdc": 1_000_000,
                        "weekly_cap_usdc": 5_000_000,
                        "min_rate_micro": 0,
                        "approval_threshold_usdc": 0,
                        "payee_allowlist": ["payee_1"],
                        "expires_at": None,
                        "version": 1,
                        "active": True,
                    }
                },
            )
        if path == "/v1/quotes":
            return httpx.Response(
                200,
                json={
                    "quote": {
                        "id": "q_1",
                        "payer": PAYER,
                        "payee_id": "payee_1",
                        "amount_in_usdc": 100_000,
                        "rate_micro": 1_400_000_000,
                        "amount_out_cngn": 140_000_000,
                        "min_out_cngn": 139_300_000,
                        "fee_usdc": 0,
                        "spread_bps": 200,
                        "expires_at": "2026-11-28T23:59:59Z",
                    }
                },
            )
        if path == "/v1/payouts":
            return httpx.Response(
                200,
                json={
                    "payout": {
                        "id": "pay_1",
                        "quote_id": "q_1",
                        "payer": PAYER,
                        "payee_id": "payee_1",
                        "amount_in_usdc": 100_000,
                        "amount_out_cngn": 140_000_000,
                        "status": state.get("payout_status", "settled"),
                        "txid": "tx_abc",
                        "receipt_id": "rcpt_1",
                        "error_code": state.get("error_code"),
                    }
                },
            )
        if path == "/v1/receipts/rcpt_1":
            return httpx.Response(
                200,
                json={
                    "receipt": {
                        "id": "rcpt_1",
                        "txid": "tx_abc",
                        "memo_hash": "a" * 64,
                        "slot": 527197235,
                        "legs": [{"mint": "usdc"}, {"mint": "cngn"}],
                    }
                },
            )
        return httpx.Response(404, json={"code": "NOT_FOUND", "message": path})

    return handler


def make_client(state: dict, *, base_url: str = "http://api.test") -> HttpClient:
    transport = httpx.MockTransport(handler_factory(state))
    return HttpClient(
        base_url,
        payer=PAYER,
        client=httpx.Client(transport=transport, base_url=base_url),
    )


def chain_client(ok: bool = True) -> HttpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/verify-receipt"
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={"ok": ok, "memo_hash": body["memo_hash"], "txid": body["txid"], "slot": 1},
        )

    return HttpClient(
        "http://chain.test",
        client=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://chain.test"),
    )


# ------------------------------------------------------------------------- flow
def test_full_flow_passes_with_fakes():
    state: dict = {}
    api = make_client(state)

    result = run_flow(api, chain_client(), payer=PAYER, recipient=RECIPIENT, amount=100_000)

    assert result["amount_in_usdc"] == 100_000
    assert result["quote"]["rate_micro"] == 1_400_000_000
    assert result["payout"]["status"] == "settled"
    assert result["receipt"]["memo_hash"] == "a" * 64
    assert result["verify"]["ok"] is True
    assert [step["name"] for step in result["steps"]] == [
        "config",
        "balances",
        "create_payee",
        "rules",
        "quote",
        "payout_auto_submit",
        "receipt",
        "chain_verify_receipt",
    ]
    assert all(call[2] == PAYER for call in state["requests"])


def test_insufficient_usdc_is_a_skip():
    state = {"usdc": 0}
    with pytest.raises(SkipRun) as info:
        run_flow(make_client(state), chain_client(), payer=PAYER, recipient=RECIPIENT)
    assert "USDC" in info.value.reason
    assert "faucet" in info.value.reason


def test_environmental_payout_error_is_a_skip():
    state = {"payout_status": "failed", "error_code": "DESK_INVENTORY"}
    with pytest.raises(SkipRun) as info:
        run_flow(make_client(state), chain_client(), payer=PAYER, recipient=RECIPIENT)
    assert "DESK_INVENTORY" in info.value.reason


def test_real_payout_failure_is_a_fail():
    state = {"payout_status": "failed", "error_code": "PAYEE_NOT_ALLOWED"}
    with pytest.raises(FailRun) as info:
        run_flow(make_client(state), chain_client(), payer=PAYER, recipient=RECIPIENT)
    assert "PAYEE_NOT_ALLOWED" in info.value.reason


def test_chain_error_is_a_fail_not_a_skip():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/config":
            return httpx.Response(200, json={"cluster": "devnet"})
        if request.url.path == "/v1/balances":
            return httpx.Response(200, json={"usdc": 1_000_000})
        if request.url.path == "/v1/payees":
            return httpx.Response(200, json={"payee": {"id": "payee_1"}})
        if request.url.path == "/v1/rules":
            return httpx.Response(200, json={"rule": {"id": "rule_1"}})
        if request.url.path == "/v1/quotes":
            return httpx.Response(
                502, json={"ok": False, "code": "CHAIN_ERROR", "message": "desk failed"}
            )
        return httpx.Response(404)

    api = HttpClient(
        "http://api.test",
        payer=PAYER,
        client=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://api.test"),
    )

    with pytest.raises(FailRun) as info:
        run_flow(api, chain_client(), payer=PAYER, recipient=RECIPIENT)
    assert "CHAIN_ERROR" in info.value.reason


def test_unverified_receipt_is_a_fail():
    state: dict = {}
    with pytest.raises(FailRun) as info:
        run_flow(make_client(state), chain_client(ok=False), payer=PAYER, recipient=RECIPIENT)
    assert "verify-receipt" in info.value.reason


def test_amount_ceiling_is_enforced_in_the_flow():
    with pytest.raises(FailRun) as info:
        run_flow(
            make_client({}),
            chain_client(),
            payer=PAYER,
            recipient=RECIPIENT,
            amount=101_000,
        )
    assert "ceiling" in info.value.reason


def test_duplicate_payee_falls_back_to_the_list(monkeypatch):
    state: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/payees" and request.method == "POST":
            return httpx.Response(409, json={"code": "PAYEE_EXISTS", "message": "dupe"})
        if request.url.path == "/v1/payees":
            return httpx.Response(200, json={"payees": [{"id": "existing", "wallet": RECIPIENT}]})
        return handler_factory(state)(request)

    api = HttpClient(
        "http://api.test",
        payer=PAYER,
        client=httpx.Client(
            transport=httpx.MockTransport(handler), base_url="http://api.test"
        ),
    )

    result = run_flow(api, chain_client(), payer=PAYER, recipient=RECIPIENT)
    assert result["payee_id"] == "existing"


# ---------------------------------------------------------------------- helpers
def test_amount_conversion():
    assert decimal_to_base_units("0.1") == 100_000
    assert decimal_to_base_units("1") == 1_000_000
    with pytest.raises(ValueError):
        decimal_to_base_units("0.0000001")


def test_b58encode():
    assert b58encode(b"\x00" * 4) == "1111"
    assert b58encode(b"\x01") == "2"


def test_wallet_from_missing_keypair_is_a_skip(tmp_path):
    with pytest.raises(SkipRun):
        wallet_from_keypair(tmp_path / "nope.json")


def test_wallet_from_keypair(tmp_path):
    pytest.importorskip("nacl.signing")
    import json as _json

    from nacl.signing import SigningKey

    key = SigningKey.generate()
    path = tmp_path / "key.json"
    path.write_text(_json.dumps(list(bytes(key) + key.verify_key.encode())))
    assert wallet_from_keypair(path) == b58encode(key.verify_key.encode())


def test_service_env_sets_devnet_and_dev_mode():
    env = service_env()
    assert env["NR_CLUSTER"] == "devnet"
    assert env["NR_DEV_MODE"] == "1"
    assert env["NR_DESK_KEYPAIR"] == "/tmp/giro-recipient.json"
    assert env["NR_TEST_PAYER_KEYPAIR"] == "/tmp/giro-test.json"
    assert env["NR_CHAIN_PORT"] == "8791"


# ------------------------------------------------------------------------- main
def test_main_amount_ceiling_exits_nonzero(monkeypatch, capsys):
    code = main(["--amount", "1", "--no-start"])
    captured = capsys.readouterr()
    assert code == 1
    payload = json.loads(captured.out.strip().splitlines()[0])
    assert payload["status"] == "FAIL"
    assert "ceiling" in payload["reason"]


def test_main_skips_when_services_are_down(tmp_path, capsys):
    payer = tmp_path / "payer.json"
    recipient = tmp_path / "recipient.json"
    payer.write_text(json.dumps(list(range(64))))
    recipient.write_text(json.dumps(list(range(1, 65))))

    code = main(
        [
            "--no-start",
            "--payer-keypair",
            str(payer),
            "--recipient-keypair",
            str(recipient),
            "--api-url",
            "http://127.0.0.1:1",
            "--chain-url",
            "http://127.0.0.1:2",
            "--health-timeout",
            "1",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "SKIP:" in captured.err
    payload = json.loads(captured.out.strip().splitlines()[0])
    assert payload["status"] == "SKIP"
    assert "not answering" in payload["reason"]


def test_main_refuses_identical_payer_and_recipient(tmp_path, capsys):
    shared = tmp_path / "key.json"
    shared.write_text(json.dumps(list(range(64))))

    code = main(
        [
            "--no-start",
            "--payer-keypair",
            str(shared),
            "--recipient-keypair",
            str(shared),
        ]
    )

    assert code == 2
    assert "same wallet" in capsys.readouterr().err

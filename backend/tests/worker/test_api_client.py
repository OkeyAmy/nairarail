"""HTTP adapter: shape tolerance and typed errors against the contract."""

from __future__ import annotations

import httpx
import pytest

from backend.worker.api_client import (
    ApiBackend,
    Backend,
    ChainClient,
    api_url_from_env,
    build_backend,
    chain_url_from_env,
)
from backend.worker.ports import BackendError

PAYER = "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3"


def make_api(handler, **kwargs) -> ApiBackend:
    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, base_url=kwargs.pop("base_url", "http://api.test"))
    return ApiBackend("http://api.test", payer=PAYER, client=client, **kwargs)


def test_list_rules_parses_epoch_expiry_and_header():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["payer"] = request.headers.get("x-dev-payer")
        return httpx.Response(
            200,
            json=[
                {
                    "id": "rule_1",
                    "payer": PAYER,
                    "per_payout_cap_usdc": 500_000,
                    "weekly_cap_usdc": 2_000_000,
                    "min_rate_micro": 1_390_000_000,
                    "approval_threshold_usdc": 0,
                    "payee_allowlist": ["payee_1"],
                    "expires_at": 1_798_761_600,
                    "version": 2,
                    "signature": None,
                }
            ],
        )

    rules = make_api(handler).list_rules(PAYER)

    assert seen == {"path": "/v1/rules", "payer": PAYER}
    assert len(rules) == 1
    assert rules[0].expires_at == "2027-01-01T00:00:00Z"
    assert rules[0].payee_allowlist == ("payee_1",)
    assert rules[0].version == 2


def test_list_payouts_filters_statuses():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {"id": "p1", "payer": PAYER, "amount_in_usdc": 10, "status": "settled"},
                {"id": "p2", "payer": PAYER, "amount_in_usdc": 20, "status": "unknown"},
                {"id": "p3", "payer": PAYER, "amount_in_usdc": 30, "status": "failed"},
            ],
        )

    payouts = make_api(handler).list_payouts(PAYER, statuses=["unknown", "settled"])

    assert [p.id for p in payouts] == ["p1", "p2"]


def test_create_quote_parses_epoch_expiry():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/quotes"
        assert request.headers.get("x-dev-payer") == PAYER
        return httpx.Response(
            200,
            json={
                "id": "q_1",
                "payer": PAYER,
                "payee_id": "payee_1",
                "amount_in_usdc": 100_000,
                "rate_micro": 1_400_000_000,
                "amount_out_cngn": 137_200_000,
                "min_out_cngn": 136_514_000,
                "fee_usdc": 2_000,
                "spread_bps": 200,
                "expires_at": 1_795_863_943,
                "desk": "desk",
                "status": "quoted",
            },
        )

    quote = make_api(handler).create_quote(
        payee_id="payee_1", amount_in_usdc=100_000, payer=PAYER
    )

    assert quote.id == "q_1"
    assert quote.rate_micro == 1_400_000_000
    assert quote.expires_at.endswith("Z")


def test_create_payout_unwraps_the_response_and_scopes_the_payer():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["payer"] = request.headers.get("x-dev-payer")
        return httpx.Response(
            200,
            json={
                "payout": {
                    "id": "pay_1",
                    "quote_id": "q_1",
                    "payer": PAYER,
                    "payee_id": "payee_1",
                    "amount_in_usdc": 100_000,
                    "amount_out_cngn": 137_200_000,
                    "status": "settled",
                    "txid": "tx_1",
                    "receipt_id": "rcpt_1",
                    "created_at": "2026-11-28T09:00:00+00:00",
                    "updated_at": "2026-11-28T09:00:01+00:00",
                },
                "unsigned_tx": None,
                "receipt": {"id": "rcpt_1"},
            },
        )

    payout = make_api(handler).create_payout("q_1", auto_submit=True, payer="payer_b")

    assert seen["payer"] == "payer_b"
    assert payout.id == "pay_1"
    assert payout.status == "settled"
    assert payout.receipt_id == "rcpt_1"
    assert payout.created_at == "2026-11-28T09:00:00Z"


def test_error_envelope_is_typed_and_retryability_is_inferred():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            502, json={"ok": False, "code": "CHAIN_ERROR", "message": "desk failed"}
        )

    with pytest.raises(BackendError) as info:
        make_api(handler).create_quote(payee_id="p", amount_in_usdc=1, payer=PAYER)

    assert info.value.code == "CHAIN_ERROR"
    assert info.value.retryable is True


def test_validation_error_is_not_retryable():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"ok": False, "code": "VALIDATION", "message": "bad payee"}
        )

    with pytest.raises(BackendError) as info:
        make_api(handler).create_quote(payee_id="p", amount_in_usdc=1, payer=PAYER)

    assert info.value.retryable is False


def test_network_error_is_retryable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(BackendError) as info:
        make_api(handler).health()

    assert info.value.code == "NETWORK"
    assert info.value.retryable is True


def test_desk_state_sends_the_payer_header():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["payer"] = request.headers.get("x-dev-payer")
        return httpx.Response(200, json={"usdc": 1, "cngn": 2, "rate_micro": 3, "paused": False})

    state = make_api(handler).desk_state(payer=PAYER)

    assert seen["payer"] == PAYER
    assert state["cngn"] == 2


def test_chain_verify_receipt():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/verify-receipt"
        return httpx.Response(200, json={"ok": True, "memo_hash": "abc", "slot": 1})

    client = ChainClient(
        "http://chain.test",
        client=httpx.Client(transport=httpx.MockTransport(handler), base_url="http://chain.test"),
    )

    assert client.verify_receipt(txid="tx", memo_hash="abc")["ok"] is True


def test_env_urls(monkeypatch):
    monkeypatch.delenv("NR_API_URL", raising=False)
    monkeypatch.setenv("NR_API_HOST", "127.0.0.1")
    monkeypatch.setenv("NR_API_PORT", "9999")
    monkeypatch.delenv("NR_CHAIN_URL", raising=False)
    monkeypatch.setenv("NR_CHAIN_PORT", "9998")

    assert api_url_from_env() == "http://127.0.0.1:9999"
    assert chain_url_from_env() == "http://127.0.0.1:9998"


def test_build_backend_uses_env(monkeypatch):
    monkeypatch.setenv("NR_API_URL", "http://api.example:1234")
    monkeypatch.setenv("NR_CHAIN_URL", "http://chain.example:5678")
    monkeypatch.setenv("NR_DEV_MODE", "1")

    backend = build_backend(payer=PAYER)

    assert isinstance(backend, Backend)
    assert backend.api.base_url == "http://api.example:1234"
    assert backend.chain.base_url == "http://chain.example:5678"
    assert backend.api.dev_mode is True

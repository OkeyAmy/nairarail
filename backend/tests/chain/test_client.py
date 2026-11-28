"""ChainClient: request shape, normalisation and typed errors (no network)."""

from __future__ import annotations

import json
import pathlib
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx  # noqa: E402

from backend.chain import (  # noqa: E402
    ChainClient,
    ChainError,
    ChainResponseError,
    ChainTransportError,
)

PAYER = "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3"
DESK = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"
RECIPIENT = "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv"
TXID = "2xCtrFx3eG7XpoHUJEWGrtuWgM4esfbGTUSG3N3PCLB4TP4hUG2jYm7P8bModFQydhHQiiv4dwSPi2vtFWeXsTZ9"


class Recorder:
    def __init__(self, response=None, status=200, exc=None):
        self.requests: list[httpx.Request] = []
        self.response = response
        self.status = status
        self.exc = exc

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.exc is not None:
            raise self.exc
        return httpx.Response(self.status, json=self.response)


def client_with(recorder, **kwargs):
    transport = httpx.MockTransport(recorder)
    http_client = httpx.Client(base_url="http://chain.test", transport=transport)
    return ChainClient(base_url="http://chain.test", client=http_client, **kwargs)


class ClientTests(unittest.TestCase):
    def test_health_passthrough(self):
        rec = Recorder({"ok": True, "cluster": "devnet", "desk": DESK})
        client = client_with(rec)
        health = client.health()
        self.assertEqual(health["cluster"], "devnet")
        self.assertEqual(str(rec.requests[0].url), "http://chain.test/health")

    def test_balances_are_ints(self):
        rec = Recorder(
            {"ok": True, "wallet": DESK, "usdc": "5000000", "cngn": "2969999995", "sol": "2195000"}
        )
        balances = client_with(rec).balances(DESK)
        self.assertEqual(balances["usdc"], 5_000_000)
        self.assertEqual(balances["cngn"], 2_969_999_995)
        self.assertEqual(balances["sol"], 2_195_000)
        self.assertEqual(rec.requests[0].url.params["wallet"], DESK)

    def test_build_fill_sends_exact_body(self):
        rec = Recorder(
            {
                "ok": True,
                "tx_base64": "AA==",
                "memo": "{}",
                "memo_hash": "a" * 64,
                "blockhash": "BH",
                "last_valid_block_height": 123,
                "legs": [],
            }
        )
        client_with(rec).build_fill(PAYER, DESK, RECIPIENT, 100_000, 137_200_000, 1_400_000_000, "q_1")
        body = json.loads(rec.requests[0].content)
        self.assertEqual(
            body,
            {
                "payer": PAYER,
                "desk": DESK,
                "recipient": RECIPIENT,
                "usdc": 100_000,
                "cngn": 137_200_000,
                "rate_micro": 1_400_000_000,
                "nonce": "q_1",
            },
        )

    def test_build_fill_coerces_digit_strings(self):
        rec = Recorder({"ok": True, "legs": []})
        client_with(rec).build_fill(PAYER, DESK, RECIPIENT, "100000", "137200000", "1400000000", "q")
        body = json.loads(rec.requests[0].content)
        self.assertIsInstance(body["usdc"], int)

    def test_build_fill_rejects_float_amount_locally(self):
        rec = Recorder({"ok": True})
        with self.assertRaises(ChainError) as ctx:
            client_with(rec).build_fill(PAYER, DESK, RECIPIENT, 0.1, 1, 1, "q")
        self.assertEqual(ctx.exception.code, "VALIDATION")
        self.assertEqual(rec.requests, [])

    def test_build_fill_rejects_bad_pubkey_locally(self):
        rec = Recorder({"ok": True})
        with self.assertRaises(ChainError):
            client_with(rec).build_fill("nope", DESK, RECIPIENT, 1, 1, 1, "q")
        self.assertEqual(rec.requests, [])

    def test_submit_fill_passes_sign_payer(self):
        rec = Recorder({"ok": True, "txid": TXID, "legs": []})
        client_with(rec).submit_fill("AA==", sign_payer=True, last_valid_block_height=456)
        body = json.loads(rec.requests[0].content)
        self.assertEqual(body["sign_payer"], True)
        self.assertEqual(body["last_valid_block_height"], 456)
        self.assertNotIn("mode", body)

    def test_build_fill_passes_vault_mode(self):
        rec = Recorder(
            {
                "ok": True,
                "mode": "vault",
                "tx_base64": "AA==",
                "memo": "{}",
                "memo_hash": "a" * 64,
                "blockhash": "BH",
                "last_valid_block_height": 123,
                "legs": [],
            }
        )
        body = client_with(rec).build_fill(
            PAYER, DESK, RECIPIENT, 100_000, 137_200_000, 1_400_000_000, "q_1", mode="vault"
        )
        sent = json.loads(rec.requests[0].content)
        self.assertEqual(sent["mode"], "vault")
        self.assertEqual(body["mode"], "vault")

    def test_submit_fill_passes_vault_mode(self):
        rec = Recorder({"ok": True, "mode": "vault", "txid": TXID, "legs": []})
        client_with(rec).submit_fill("AA==", mode="vault")
        body = json.loads(rec.requests[0].content)
        self.assertEqual(body["mode"], "vault")
        self.assertIs(body["sign_payer"], False)

    def test_invalid_mode_is_rejected_locally(self):
        rec = Recorder({"ok": True, "legs": []})
        with self.assertRaises(ChainError) as ctx:
            client_with(rec).build_fill(
                PAYER, DESK, RECIPIENT, 1, 1, 1, "q", mode="agent"
            )
        self.assertEqual(ctx.exception.code, "VALIDATION")
        self.assertEqual(rec.requests, [])

    def test_vault_not_configured_is_a_known_code(self):
        rec = Recorder(
            {"ok": False, "code": "VAULT_NOT_CONFIGURED", "message": "not configured"},
            status=503,
        )
        with self.assertRaises(ChainResponseError) as ctx:
            client_with(rec).build_fill(
                PAYER, DESK, RECIPIENT, 1, 1, 1, "q", mode="vault"
            )
        self.assertEqual(ctx.exception.code, "VAULT_NOT_CONFIGURED")
        self.assertEqual(ctx.exception.status, 503)

    def test_submit_fill_rejects_empty_tx(self):
        rec = Recorder({"ok": True})
        with self.assertRaises(ChainError):
            client_with(rec).submit_fill("")
        self.assertEqual(rec.requests, [])

    def test_verify_receipt_sends_hash(self):
        rec = Recorder({"ok": True, "checks": {}})
        client_with(rec).verify_receipt(TXID, "a" * 64)
        body = json.loads(rec.requests[0].content)
        self.assertEqual(body, {"txid": TXID, "memo_hash": "a" * 64})

    def test_error_envelope_becomes_typed_error(self):
        rec = Recorder(
            {"ok": False, "code": "DESK_INVENTORY", "message": "short", "detail": {"need": 1}},
            status=409,
        )
        with self.assertRaises(ChainResponseError) as ctx:
            client_with(rec).build_fill(PAYER, DESK, RECIPIENT, 1, 1, 1, "q")
        err = ctx.exception
        self.assertEqual(err.code, "DESK_INVENTORY")
        self.assertEqual(err.status, 409)
        self.assertEqual(err.detail, {"need": 1})
        self.assertTrue(err.retryable)
        self.assertEqual(err.to_dict()["code"], "DESK_INVENTORY")

    def test_unknown_outcome_is_not_retryable(self):
        rec = Recorder(
            {"ok": False, "code": "UNKNOWN_OUTCOME", "message": "timeout", "detail": {"txid": "x"}},
            status=504,
        )
        with self.assertRaises(ChainResponseError) as ctx:
            client_with(rec).submit_fill("AA==")
        self.assertEqual(ctx.exception.code, "UNKNOWN_OUTCOME")
        self.assertFalse(ctx.exception.retryable)

    def test_unknown_outcome_with_http_200_keeps_the_txid(self):
        # Post-submit failures come back as HTTP 200 with ok:false. The client
        # must still raise (so the caller can mark unknown) and keep the txid.
        sig = "5" * 88
        rec = Recorder(
            {
                "ok": False,
                "code": "UNKNOWN_OUTCOME",
                "status": "unknown",
                "txid": sig,
                "message": "confirmation timed out; do not retry blindly",
                "detail": {"txid": sig},
            },
            status=200,
        )
        with self.assertRaises(ChainResponseError) as ctx:
            client_with(rec).submit_fill("AA==")
        err = ctx.exception
        self.assertEqual(err.code, "UNKNOWN_OUTCOME")
        self.assertEqual(err.status, 200)
        self.assertEqual(err.txid, sig)
        self.assertEqual(err.detail["txid"], sig)
        self.assertEqual(err.to_dict()["txid"], sig)
        self.assertFalse(err.retryable)

    def test_confirmed_on_chain_failure_keeps_the_txid(self):
        sig = "7" * 88
        rec = Recorder(
            {
                "ok": False,
                "code": "CHAIN_ERROR",
                "status": "failed",
                "txid": sig,
                "message": "transaction failed on-chain",
                "detail": {"err": {"InstructionError": [1, "Custom"]}, "txid": sig},
            },
            status=200,
        )
        with self.assertRaises(ChainResponseError) as ctx:
            client_with(rec).submit_fill("AA==")
        self.assertEqual(ctx.exception.code, "CHAIN_ERROR")
        self.assertEqual(ctx.exception.txid, sig)
        self.assertEqual(ctx.exception.status, 200)

    def test_unknown_code_is_mapped_to_chain_error(self):
        rec = Recorder({"ok": False, "code": "WAT", "message": "?"}, status=500)
        with self.assertRaises(ChainResponseError) as ctx:
            client_with(rec).health()
        self.assertEqual(ctx.exception.code, "CHAIN_ERROR")

    def test_http_error_without_envelope(self):
        rec = Recorder({"nope": True}, status=502)
        with self.assertRaises(ChainResponseError) as ctx:
            client_with(rec).health()
        self.assertEqual(ctx.exception.code, "CHAIN_ERROR")
        self.assertEqual(ctx.exception.status, 502)

    def test_timeout_is_a_transport_error(self):
        rec = Recorder(exc=httpx.ReadTimeout("slow"))
        with self.assertRaises(ChainTransportError) as ctx:
            client_with(rec).health()
        self.assertEqual(ctx.exception.code, "CHAIN_TIMEOUT")
        self.assertTrue(ctx.exception.retryable)

    def test_connection_error_is_a_transport_error(self):
        rec = Recorder(exc=httpx.ConnectError("refused"))
        with self.assertRaises(ChainTransportError) as ctx:
            client_with(rec).health()
        self.assertEqual(ctx.exception.code, "CHAIN_ERROR")

    def test_non_json_body_is_a_transport_error(self):
        def handler(request):
            return httpx.Response(200, text="<html>")

        http_client = httpx.Client(base_url="http://chain.test", transport=httpx.MockTransport(handler))
        client = ChainClient(base_url="http://chain.test", client=http_client)
        with self.assertRaises(ChainTransportError):
            client.health()

    def test_default_base_url_from_env(self):
        import os

        old = os.environ.get("NR_CHAIN_URL")
        try:
            os.environ["NR_CHAIN_URL"] = "http://127.0.0.1:9999/"
            client = ChainClient()
            self.assertEqual(client.base_url, "http://127.0.0.1:9999")
            client.close()
        finally:
            if old is None:
                os.environ.pop("NR_CHAIN_URL", None)
            else:
                os.environ["NR_CHAIN_URL"] = old


if __name__ == "__main__":
    unittest.main()

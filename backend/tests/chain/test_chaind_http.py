"""Chain adapter over HTTP: health, refuse-before-sign, verification.

The offline tests need no RPC. The live-read tests are skipped when devnet is
unreachable. No transaction is sent in this file.
"""

from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
REPO_ROOT = HERE.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import service_harness as harness  # noqa: E402

REAL_TXID = "2xCtrFx3eG7XpoHUJEWGrtuWgM4esfbGTUSG3N3PCLB4TP4hUG2jYm7P8bModFQydhHQiiv4dwSPi2vtFWeXsTZ9"
REAL_MEMO_HASH = "1fa0413be928f66d4865447242058837b40615495368fae7715419fca6ef79d5"
DENIED = "At62bHQuPUKBF8LsC4Gzm4pyPCGCYHr8ChvkXULq3UFR"


@unittest.skipUnless(
    pathlib.Path("/tmp/giro-recipient.json").exists(), "desk keypair is missing"
)
class ChaindHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.chaind = harness.ChaindProcess().start()
        except Exception as exc:  # pragma: no cover - environment failure
            raise unittest.SkipTest(f"chaind could not start: {exc}")
        cls.url = cls.chaind.base_url
        cls.live = harness.rpc_reachable()

    @classmethod
    def tearDownClass(cls):
        cls.chaind.stop()

    # ------------------------------------------------------------- offline

    def test_health(self):
        response = harness.get(self.url, "/health")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["cluster"], "devnet")
        self.assertEqual(body["desk"], harness.DESK)
        self.assertEqual(body["usdc_mint"], "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU")
        self.assertEqual(body["cngn_mint"], "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg")
        self.assertEqual(body["decimals"], 6)
        self.assertTrue(body["dev_mode"])
        self.assertTrue(body["sign_payer_available"])
        self.assertEqual(body["agent_mode"], "payer")
        self.assertIs(body["vault_configured"], False)

    def test_vault_build_without_config_is_503(self):
        with harness.ChaindProcess(
            extra_env={"NR_AGENT_MODE": "vault"}
        ) as vaultd:
            response = harness.post(
                vaultd.base_url,
                "/build-fill",
                {
                    "mode": "vault",
                    "desk": harness.DESK,
                    "recipient": harness.RECIPIENT,
                    "usdc": 100_000,
                    "cngn": 140_000_000,
                    "rate_micro": 1_400_000_000,
                    "nonce": "q_test",
                },
            )
        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "VAULT_NOT_CONFIGURED")
        self.assertIn("NR_MANDATE", body["detail"]["missing"])

    def test_unknown_route_is_404(self):
        response = harness.get(self.url, "/nope")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], "NOT_FOUND")

    def test_build_fill_refuses_a_foreign_desk_before_rpc(self):
        response = harness.post(
            self.url,
            "/build-fill",
            {
                "payer": harness.PAYER,
                "desk": harness.RECIPIENT,
                "recipient": harness.RECIPIENT,
                "usdc": 100_000,
                "cngn": 137_200_000,
                "rate_micro": 1_400_000_000,
                "nonce": "q_test",
            },
        )
        self.assertEqual(response.status_code, 400)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "VALIDATION")
        self.assertIn("desk", body["message"])

    def test_build_fill_allows_the_owner_wallet_as_payer(self):
        response = harness.post(
            self.url,
            "/build-fill",
            {
                "payer": DENIED,
                "desk": harness.DESK,
                "recipient": harness.RECIPIENT,
                "usdc": 100_000,
                "cngn": 137_200_000,
                "rate_micro": 1_400_000_000,
                "nonce": "q_test",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json().get("ok"))

    def test_build_fill_refuses_a_foreign_desk(self):
        response = harness.post(
            self.url,
            "/build-fill",
            {
                "payer": harness.PAYER,
                "desk": DENIED,
                "recipient": harness.RECIPIENT,
                "usdc": 100_000,
                "cngn": 137_200_000,
                "rate_micro": 1_400_000_000,
                "nonce": "q_test",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "VALIDATION")
        self.assertIn("desk", response.json()["message"])

    def test_build_fill_rejects_missing_fields(self):
        for body in ({}, {"payer": harness.PAYER}, {"payer": harness.PAYER, "desk": harness.DESK}):
            response = harness.post(self.url, "/build-fill", body)
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(response.json()["code"], "VALIDATION")

    def test_build_fill_rejects_above_service_max(self):
        response = harness.post(
            self.url,
            "/build-fill",
            {
                "payer": harness.PAYER,
                "desk": harness.DESK,
                "recipient": harness.RECIPIENT,
                "usdc": 60_000_000,
                "cngn": 82_320_000_000,
                "rate_micro": 1_400_000_000,
                "nonce": "q_test",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "VALIDATION")

    def test_submit_fill_rejects_non_base64(self):
        response = harness.post(self.url, "/submit-fill", {"tx_base64": "!!not-base64!!"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "VALIDATION")

    def test_submit_fill_refuses_a_tampered_transaction(self):
        tampered = harness.probe_tampered_tx("extra")
        response = harness.post(
            self.url, "/submit-fill", {"tx_base64": tampered["tx_base64"], "sign_payer": True}
        )
        self.assertEqual(response.status_code, 403)
        body = response.json()
        self.assertEqual(body["code"], "SIGNING_REFUSED")
        self.assertIn("instructions", body["message"])

    def test_submit_fill_refuses_a_moved_destination(self):
        tampered = harness.probe_tampered_tx("destination")
        response = harness.post(
            self.url, "/submit-fill", {"tx_base64": tampered["tx_base64"], "sign_payer": True}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "SIGNING_REFUSED")

    def test_verify_receipt_rejects_a_bad_txid(self):
        response = harness.post(self.url, "/verify-receipt", {"txid": "not-a-signature"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "VALIDATION")

    # --------------------------------------------------------- live reads

    def test_balances_for_the_desk(self):
        if not self.live:
            self.skipTest("devnet RPC unreachable")
        response = harness.get(self.url, f"/balances?wallet={harness.DESK}")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["wallet"], harness.DESK)
        self.assertGreaterEqual(int(body["usdc"]), 5_000_000)
        self.assertGreater(int(body["cngn"]), 0)
        self.assertGreater(int(body["sol"]), 0)
        self.assertEqual(body["decimals"], 6)

    def test_build_fill_returns_a_desk_signed_partial_tx(self):
        if not self.live:
            self.skipTest("devnet RPC unreachable")
        response = harness.post(
            self.url,
            "/build-fill",
            {
                "payer": harness.PAYER,
                "desk": harness.DESK,
                "recipient": harness.RECIPIENT,
                "usdc": 100_000,
                "cngn": 137_200_000,
                "rate_micro": 1_400_000_000,
                "nonce": "q_http_test",
            },
            timeout=120.0,
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(
            hashlib.sha256(body["memo"].encode("utf8")).hexdigest(), body["memo_hash"]
        )
        memo = json.loads(body["memo"])
        self.assertEqual(memo["usdc"], "100000")
        self.assertEqual(memo["cngn"], "137200000")
        self.assertEqual(memo["nonce"], "q_http_test")
        self.assertEqual([leg["kind"] for leg in body["legs"]], ["usdc", "cngn"])
        self.assertGreater(body["last_valid_block_height"], 0)
        self.assertIsNotNone(body["simulation"])
        self.assertTrue(body["simulation"]["ok"])
        raw = base64.b64decode(body["tx_base64"])
        self.assertEqual(raw[0], 2)
        # The desk co-signs at build time so wallets that refuse a transaction
        # with an empty co-signer slot can still sign it. The payer slot stays
        # empty: only At62 can authorise the USDC leg.
        self.assertTrue(body["desk_signed"])
        self.assertEqual(raw[1:65], b"\x00" * 64)
        self.assertNotEqual(raw[65:129], b"\x00" * 64)

    def test_verify_receipt_against_a_real_confirmed_fill(self):
        if not self.live:
            self.skipTest("devnet RPC unreachable")
        response = harness.post(
            self.url, "/verify-receipt", {"txid": REAL_TXID, "memo_hash": REAL_MEMO_HASH}
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["slot"], 527_197_235)
        self.assertEqual(body["memo_hash"], REAL_MEMO_HASH)
        self.assertIs(body["hash_ok"], True)
        self.assertEqual([leg["amount"] for leg in body["legs"]], ["5000000", "7000000000"])
        self.assertIs(body["checks"]["ata_ok"], True)

    def test_verify_receipt_detects_a_wrong_hash(self):
        if not self.live:
            self.skipTest("devnet RPC unreachable")
        response = harness.post(
            self.url, "/verify-receipt", {"txid": REAL_TXID, "memo_hash": "0" * 64}
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertIs(body["hash_ok"], False)
        self.assertEqual(body["memo_hash"], REAL_MEMO_HASH)


if __name__ == "__main__":
    unittest.main()

"""One real devnet fill at 0.1 USDC, behind NR_E2E=1.

Builds, co-signs (desk + dev test payer), submits, confirms and re-verifies the
receipt. Amounts are the smallest useful size; the payer keeps the rest.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
REPO_ROOT = HERE.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import service_harness as harness  # noqa: E402

USDC = 100_000
CNGN = 137_200_000
RATE_MICRO = 1_400_000_000

E2E = os.environ.get("NR_E2E") == "1"


@unittest.skipUnless(E2E, "set NR_E2E=1 to run one real devnet fill")
@unittest.skipUnless(pathlib.Path("/tmp/giro-test.json").exists(), "payer keypair is missing")
class DevnetFillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chaind = harness.ChaindProcess().start()
        cls.url = cls.chaind.base_url

    @classmethod
    def tearDownClass(cls):
        cls.chaind.stop()

    def balances(self, wallet):
        response = harness.get(self.url, f"/balances?wallet={wallet}")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        return {k: int(body[k]) for k in ("usdc", "cngn", "sol")}

    def test_one_atomic_fill_and_receipt(self):
        payer_before = self.balances(harness.PAYER)
        desk_before = self.balances(harness.DESK)
        recipient_before = self.balances(harness.RECIPIENT)

        if payer_before["usdc"] < USDC:
            self.skipTest("test payer has no USDC")
        if desk_before["cngn"] < CNGN:
            self.skipTest("desk has no cNGN inventory")
        if payer_before["sol"] < 50_000:
            self.skipTest("test payer has no SOL for the fee")

        build = harness.post(
            self.url,
            "/build-fill",
            {
                "payer": harness.PAYER,
                "desk": harness.DESK,
                "recipient": harness.RECIPIENT,
                "usdc": USDC,
                "cngn": CNGN,
                "rate_micro": RATE_MICRO,
                "nonce": f"q_e2e_{os.getpid()}",
            },
            timeout=120.0,
        )
        self.assertEqual(build.status_code, 200, build.text)
        built = build.json()
        self.assertTrue(built["ok"])
        self.assertEqual(built["memo_hash"], hashlib.sha256(built["memo"].encode()).hexdigest())

        submit = harness.post(
            self.url,
            "/submit-fill",
            {
                "tx_base64": built["tx_base64"],
                "sign_payer": True,
                "last_valid_block_height": built["last_valid_block_height"],
            },
            timeout=180.0,
        )
        self.assertEqual(submit.status_code, 200, submit.text)
        settled = submit.json()
        self.assertTrue(settled["ok"])
        self.assertEqual(settled["memo_hash"], built["memo_hash"])
        self.assertTrue(settled["checks"]["err_ok"])
        self.assertTrue(settled["checks"]["amounts_ok"])
        self.assertTrue(64 <= len(settled["txid"]) <= 88)

        after = settled["balances"]
        self.assertEqual(int(after["payer"]["usdc"]), payer_before["usdc"] - USDC)
        self.assertEqual(int(after["desk"]["usdc"]), desk_before["usdc"] + USDC)
        self.assertEqual(int(after["desk"]["cngn"]), desk_before["cngn"] - CNGN)
        self.assertEqual(int(after["recipient"]["cngn"]), recipient_before["cngn"] + CNGN)

        verify = harness.post(
            self.url,
            "/verify-receipt",
            {"txid": settled["txid"], "memo_hash": settled["memo_hash"]},
        )
        self.assertEqual(verify.status_code, 200, verify.text)
        receipt = verify.json()
        self.assertTrue(receipt["ok"])
        self.assertIs(receipt["hash_ok"], True)
        self.assertEqual(receipt["slot"], settled["slot"])
        self.assertEqual(
            [leg["amount"] for leg in receipt["legs"]], [str(USDC), str(CNGN)]
        )


if __name__ == "__main__":
    unittest.main()

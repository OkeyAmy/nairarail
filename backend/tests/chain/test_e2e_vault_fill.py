"""One real devnet vault-mode fill at 0.1 USDC, behind NR_E2E=1.

The mandate's agent spends 0.1 USDC from the vault, the desk co-signs the cNGN
leg, and the payer never signs. The test funds the vault first (0.1 USDC) and
refreshes the registrar attestation if it is close to expiry.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
REPO_ROOT = HERE.parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import service_harness as harness  # noqa: E402

PROBE = HERE / "vault_e2e_probe.mjs"

USDC = 100_000
CNGN = 140_000_000
RATE_MICRO = 1_400_000_000

MANDATE = os.environ.get(
    "NR_MANDATE", "3yPe3MWdbwCqAYVMhib7H5Kc54G5jyq5th7Z4wVZoNZy"
)
AGENT = os.environ.get(
    "NR_AGENT_WALLET", "H26vhtKFFhHrg4azsQtAzZ9NGi7h9cRaGRkpQ2RVkWLS"
)
OWNER = os.environ.get(
    "NR_OWNER", "eawtR1hhW8tckcnheFUnEtsNehwo5NCiW8N9p8drYgq"
)
VAULT_TOKEN = os.environ.get(
    "NR_VAULT_TOKEN", "8Ps36wCPTT1jB5Qf5QNnNkEXEnpvNzinD6jzUdwKAU4G"
)
TRACKER = os.environ.get(
    "NR_TRACKER", "BRU7QP1yFHSJDiHTtzQxVxZKEqaAjFg3xDtJPYJQNQmk"
)
ATTESTATION = os.environ.get(
    "NR_ATTESTATION", "HgnBuQr8RgpGRgzomoSPfu1ghYU519QdFcBm6XMGet2y"
)
AGENT_KEYPAIR = os.environ.get(
    "NR_AGENT_KEYPAIR", "/tmp/giro-agent-1795867369611.json"
)

E2E = os.environ.get("NR_E2E") == "1"
KEY_FILES = [
    pathlib.Path("/tmp/giro-test.json"),
    pathlib.Path("/tmp/giro-recipient.json"),
    pathlib.Path("/tmp/giro-recipient2.json"),
    pathlib.Path(AGENT_KEYPAIR),
]


def probe(*args):
    proc = subprocess.run(
        ["node", str(PROBE), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    payload = json.loads(lines[-1]) if lines else {}
    return proc, payload


def vault_env() -> dict:
    return {
        "NR_AGENT_MODE": "vault",
        "NR_MANDATE": MANDATE,
        "NR_AGENT_KEYPAIR": AGENT_KEYPAIR,
        "NR_OWNER": OWNER,
        "NR_VAULT_TOKEN": VAULT_TOKEN,
        "NR_TRACKER": TRACKER,
        "NR_ATTESTATION": ATTESTATION,
    }


@unittest.skipUnless(E2E, "set NR_E2E=1 to run one real devnet vault fill")
@unittest.skipUnless(all(p.exists() for p in KEY_FILES), "devnet test keypairs are missing")
class DevnetVaultFillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proc, info = probe("info")
        if proc.returncode != 0 or not info.get("ok"):
            raise unittest.SkipTest(f"vault probe failed: {proc.stderr}\n{info}")
        if info["agent"] != AGENT or info["owner"] != OWNER:
            raise unittest.SkipTest(
                f"mandate identities do not match: {info['agent']} / {info['owner']}"
            )
        if not info["desk_usdc_ata_exists"] or not info["recipient_cngn_ata_exists"]:
            proc, created = probe("ensure-atas")
            if proc.returncode != 0 or not created.get("ok"):
                raise unittest.SkipTest(f"could not create token accounts: {created}")

        proc, attested = probe("attest")
        if proc.returncode != 0 or not attested.get("ok"):
            raise unittest.SkipTest(f"could not attest the mandate: {attested}")

        proc, funded = probe("fund", "--amount", str(USDC))
        if proc.returncode != 0 or not funded.get("ok"):
            raise unittest.SkipTest(f"could not fund the vault: {funded}")

        proc, info = probe("info")
        if proc.returncode != 0 or not info.get("ok"):
            raise unittest.SkipTest(f"could not re-read the vault: {proc.stderr}")

        cls.chaind = harness.ChaindProcess(extra_env=vault_env()).start()
        cls.url = cls.chaind.base_url
        cls.info = info

    @classmethod
    def tearDownClass(cls):
        cls.chaind.stop()

    def test_one_atomic_vault_fill_and_receipt(self):
        build = harness.post(
            self.url,
            "/build-fill",
            {
                "mode": "vault",
                "desk": harness.DESK,
                "recipient": harness.RECIPIENT,
                "usdc": USDC,
                "cngn": CNGN,
                "rate_micro": RATE_MICRO,
                "nonce": f"q_vault_e2e_{os.getpid()}",
            },
            timeout=120.0,
        )
        self.assertEqual(build.status_code, 200, build.text)
        built = build.json()
        self.assertTrue(built["ok"])
        self.assertEqual(built["mode"], "vault")
        self.assertIs(built["payer_required"], False)
        self.assertEqual(
            built["memo_hash"], hashlib.sha256(built["memo"].encode()).hexdigest()
        )
        memo = json.loads(built["memo"])
        self.assertEqual(memo["mode"], "vault")
        self.assertEqual(memo["mandate"], MANDATE)
        self.assertEqual(memo["agent"], AGENT)
        self.assertNotIn("payer", memo)
        self.assertLessEqual(len(base64.b64decode(built["tx_base64"])), 1232)
        self.assertEqual([leg["kind"] for leg in built["legs"]], ["usdc", "cngn"])

        submit = harness.post(
            self.url,
            "/submit-fill",
            {
                "mode": "vault",
                "tx_base64": built["tx_base64"],
                "last_valid_block_height": built["last_valid_block_height"],
            },
            timeout=180.0,
        )
        self.assertEqual(submit.status_code, 200, submit.text)
        settled = submit.json()
        self.assertTrue(settled["ok"], settled)
        self.assertEqual(settled["mode"], "vault")
        self.assertEqual(settled["memo_hash"], built["memo_hash"])
        self.assertEqual(settled["fee_payer"], AGENT)
        for check in (
            "err_ok",
            "memo_ok",
            "usdc_leg_ok",
            "cngn_leg_ok",
            "amounts_ok",
            "ata_ok",
        ):
            self.assertIs(settled["checks"][check], True, check)
        self.assertEqual(
            [leg["amount"] for leg in settled["legs"]], [str(USDC), str(CNGN)]
        )
        self.assertTrue(64 <= len(settled["txid"]) <= 88)

        # Both legs moved: the vault paid USDC, the desk paid cNGN, the
        # recipient received cNGN.
        before = self.info
        balances = settled["balances"]
        self.assertEqual(
            int(balances["vault"]["usdc"]), int(before["vault_usdc"]) - USDC
        )
        self.assertEqual(
            int(balances["desk"]["cngn"]), int(before["desk_cngn"]) - CNGN
        )
        self.assertEqual(
            int(balances["recipient"]["cngn"]),
            int(before["recipient_cngn"]) + CNGN,
        )

        verify = harness.post(
            self.url,
            "/verify-receipt",
            {"txid": settled["txid"], "memo_hash": settled["memo_hash"]},
        )
        self.assertEqual(verify.status_code, 200, verify.text)
        receipt = verify.json()
        self.assertTrue(receipt["ok"], receipt)
        self.assertIs(receipt["hash_ok"], True)
        self.assertEqual(receipt["mode"], "vault")
        self.assertEqual(receipt["slot"], settled["slot"])
        self.assertEqual(
            [leg["amount"] for leg in receipt["legs"]], [str(USDC), str(CNGN)]
        )
        print(f"\nVAULT_FILL_TXID={settled['txid']}")
        print(f"VAULT_FILL_SLOT={settled['slot']}")
        print(f"VAULT_FILL_EXPLORER={settled.get('explorer')}")


if __name__ == "__main__":
    unittest.main()

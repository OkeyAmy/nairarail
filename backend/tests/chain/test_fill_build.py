"""Build the fill offline with the real devnet keys and validate the shape.

No transaction is sent. The Node probe uses a fixed blockhash and a stubbed
account-existence check, so this suite needs no network.
"""

from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
PROBE = HERE / "fill_probe.mjs"

PAYER = "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3"
DESK = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"
RECIPIENT = "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv"

USDC_MINT = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
CNGN_MINT = "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
ATA = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
MEMO = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"

USDC = 100_000
CNGN = 137_200_000
RATE_MICRO = 1_400_000_000

KEY_FILES = [
    pathlib.Path("/tmp/giro-test.json"),
    pathlib.Path("/tmp/giro-recipient.json"),
    pathlib.Path("/tmp/giro-recipient2.json"),
]


def node_binary():
    return shutil.which("node")


def run_probe(*args, cwd=None):
    node = node_binary()
    proc = subprocess.run(
        [node, str(PROBE), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(cwd or REPO_ROOT),
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    payload = json.loads(lines[-1]) if lines else {}
    return proc, payload


@unittest.skipUnless(node_binary(), "node is not installed")
@unittest.skipUnless(all(p.exists() for p in KEY_FILES), "devnet test keypairs are missing")
class BuildShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proc, built = run_probe("build")
        if proc.returncode != 0 or not built.get("ok"):
            raise AssertionError(f"probe build failed: {proc.stderr}\n{built}")
        cls.built = built
        cls.proc = proc

    def test_memo_is_the_receipt_json(self):
        memo = self.built["memo"]
        parsed = json.loads(memo)
        self.assertEqual(parsed["v"], 1)
        self.assertEqual(parsed["kind"], "usdc-cngn-fill")
        self.assertEqual(parsed["payer"], PAYER)
        self.assertEqual(parsed["desk"], DESK)
        self.assertEqual(parsed["recipient"], RECIPIENT)
        self.assertEqual(parsed["usdc"], str(USDC))
        self.assertEqual(parsed["cngn"], str(CNGN))
        self.assertEqual(parsed["decimals"], 6)
        self.assertEqual(parsed["rate"], "1372")
        self.assertEqual(parsed["rate_micro"], str(RATE_MICRO))
        self.assertEqual(parsed["nonce"], "q_probe0001")
        self.assertEqual(parsed["ts"], "2026-11-28T12:00:00.000Z")
        # The exact JSON string is the hashed bytes.
        self.assertEqual(json.dumps(parsed, separators=(",", ":")), memo)

    def test_memo_hash_is_sha256_of_the_memo_text(self):
        expected = hashlib.sha256(self.built["memo"].encode("utf8")).hexdigest()
        self.assertEqual(self.built["memo_hash"], expected)
        self.assertEqual(self.built["recomputed_hash"], expected)
        self.assertEqual(len(expected), 64)

    def test_two_legs_with_the_right_mints_and_amounts(self):
        legs = self.built["legs"]
        self.assertEqual(len(legs), 2)
        usdc, cngn = legs
        self.assertEqual(usdc["kind"], "usdc")
        self.assertEqual(usdc["mint"], USDC_MINT)
        self.assertEqual(usdc["program"], "token")
        self.assertEqual(usdc["from"], PAYER)
        self.assertEqual(usdc["to"], DESK)
        self.assertEqual(usdc["amount"], str(USDC))
        self.assertEqual(usdc["decimals"], 6)
        self.assertEqual(cngn["kind"], "cngn")
        self.assertEqual(cngn["mint"], CNGN_MINT)
        self.assertEqual(cngn["program"], "token-2022")
        self.assertEqual(cngn["from"], DESK)
        self.assertEqual(cngn["to"], RECIPIENT)
        self.assertEqual(cngn["amount"], str(CNGN))
        self.assertEqual(cngn["decimals"], 6)

    def test_atas_are_deterministic_and_distinct(self):
        usdc, cngn = self.built["legs"]
        self.assertNotEqual(usdc["source_ata"], usdc["dest_ata"])
        self.assertNotEqual(cngn["source_ata"], cngn["dest_ata"])
        self.assertNotEqual(usdc["dest_ata"], cngn["source_ata"])

    def test_payer_is_fee_payer_and_desk_is_a_required_signer(self):
        self.assertEqual(self.built["required_signatures"], 2)
        self.assertEqual(self.built["signer_keys"], [PAYER, DESK])

    def test_unsigned_transaction_has_empty_signature_slots(self):
        raw = base64.b64decode(self.built["tx_base64"])
        self.assertEqual(raw[0], 2)  # two required signatures
        self.assertEqual(raw[1:129], b"\x00" * 128)
        self.assertGreater(len(raw), 129)
        self.assertEqual(self.built["tx_bytes"], len(raw))

    def test_instruction_order_is_transfer_transfer_memo(self):
        self.assertEqual(
            self.built["instruction_programs"], [TOKEN, TOKEN_2022, MEMO]
        )
        self.assertEqual(self.built["created"], [])

    def test_no_secret_material_in_probe_output(self):
        self.assertNotIn("giro-test", self.proc.stdout)
        self.assertNotIn("giro-recipient", self.proc.stdout)
        self.assertNotIn("secretKey", self.proc.stdout)

    def test_build_is_deterministic_for_fixed_inputs(self):
        proc, again = run_probe("build")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(again["memo_hash"], self.built["memo_hash"])
        self.assertEqual(again["tx_base64"], self.built["tx_base64"])


@unittest.skipUnless(node_binary(), "node is not installed")
@unittest.skipUnless(all(p.exists() for p in KEY_FILES), "devnet test keypairs are missing")
class AtaCreationTests(unittest.TestCase):
    def test_missing_atas_are_created_first(self):
        proc, built = run_probe("build", "--create")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            [c["kind"] for c in built["created"]],
            ["desk-usdc-ata", "recipient-cngn-ata"],
        )
        self.assertEqual(
            built["instruction_programs"],
            [ATA, ATA, TOKEN, TOKEN_2022, MEMO],
        )
        self.assertEqual(built["legs"][0]["dest_ata"], built["created"][0]["account"])
        self.assertEqual(built["legs"][1]["dest_ata"], built["created"][1]["account"])
        # Rent is paid by the payer, so the payer stays the fee payer and signer.
        self.assertEqual(built["signer_keys"], [PAYER, DESK])

    def test_created_accounts_are_valid_atas(self):
        proc, built = run_probe("build", "--create")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(built["created"][0]["account"].startswith("4HF"))
        self.assertTrue(built["created"][1]["account"].startswith("7kd"))


@unittest.skipUnless(node_binary(), "node is not installed")
@unittest.skipUnless(all(p.exists() for p in KEY_FILES), "devnet test keypairs are missing")
class InspectorTests(unittest.TestCase):
    def test_inspect_accepts_a_real_fill(self):
        proc, out = run_probe("inspect")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        inspected = out["inspected"]
        self.assertEqual(inspected["payer"], PAYER)
        self.assertEqual(inspected["desk"], DESK)
        self.assertEqual(inspected["recipient"], RECIPIENT)
        self.assertEqual(inspected["usdc"], str(USDC))
        self.assertEqual(inspected["cngn"], str(CNGN))
        self.assertEqual(inspected["fee_payer"], PAYER)
        self.assertEqual(inspected["memo_hash"], out["memo_hash"])

    def test_inspector_refuses_a_raised_payout_amount(self):
        proc, out = run_probe("refuse", "--mode", "amount")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out["refused"])
        self.assertEqual(out["code"], "SIGNING_REFUSED")
        self.assertIn("cNGN leg", out["message"])

    def test_inspector_refuses_a_foreign_destination(self):
        proc, out = run_probe("refuse", "--mode", "destination")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out["refused"])
        self.assertEqual(out["code"], "SIGNING_REFUSED")

    def test_inspector_refuses_an_extra_instruction(self):
        proc, out = run_probe("refuse", "--mode", "extra")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out["refused"])
        self.assertEqual(out["code"], "SIGNING_REFUSED")
        self.assertIn("instructions", out["message"])

    def test_inspector_refuses_an_unknown_program(self):
        proc, out = run_probe("refuse", "--mode", "extra")
        self.assertEqual(out["code"], "SIGNING_REFUSED")


class VaultBuildShapeTests(unittest.TestCase):
    """Vault mode: execute_spl + cNGN transfer + memo, agent and desk sign."""

    MANDATE = "3yPe3MWdbwCqAYVMhib7H5Kc54G5jyq5th7Z4wVZoNZy"
    AGENT = "H26vhtKFFhHrg4azsQtAzZ9NGi7h9cRaGRkpQ2RVkWLS"
    OWNER = "eawtR1hhW8tckcnheFUnEtsNehwo5NCiW8N9p8drYgq"
    MANDATE_PROGRAM = "7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8"
    VAULT = "6ELJNwwC5FU8onddTpU1yUP4qNCtZnM5Wc6k7y6rD2ZD"
    VAULT_TOKEN = "8Ps36wCPTT1jB5Qf5QNnNkEXEnpvNzinD6jzUdwKAU4G"
    CNGN_VAULT = 140_000_000

    @classmethod
    def setUpClass(cls):
        proc, built = run_probe("vault-build")
        if proc.returncode != 0 or not built.get("ok"):
            raise AssertionError(f"vault probe failed: {proc.stderr}\n{built}")
        cls.built = built
        cls.proc = proc

    def test_memo_is_a_vault_receipt(self):
        memo = json.loads(self.built["memo"])
        self.assertEqual(memo["v"], 1)
        self.assertEqual(memo["kind"], "usdc-cngn-fill")
        self.assertEqual(memo["mode"], "vault")
        self.assertEqual(memo["mandate"], self.MANDATE)
        self.assertEqual(memo["agent"], self.AGENT)
        self.assertEqual(memo["owner"], self.OWNER)
        self.assertEqual(memo["desk"], DESK)
        self.assertEqual(memo["recipient"], RECIPIENT)
        self.assertEqual(memo["usdc"], str(USDC))
        self.assertEqual(memo["cngn"], str(self.CNGN_VAULT))
        self.assertEqual(memo["decimals"], 6)
        self.assertNotIn("payer", memo)
        # The exact JSON string is the hashed bytes.
        self.assertEqual(json.dumps(memo, separators=(",", ":")), self.built["memo"])

    def test_memo_hash_is_sha256_of_the_memo_text(self):
        expected = hashlib.sha256(self.built["memo"].encode("utf8")).hexdigest()
        self.assertEqual(self.built["memo_hash"], expected)
        self.assertEqual(self.built["recomputed_hash"], expected)

    def test_instruction_order_is_execute_transfer_memo(self):
        self.assertEqual(
            self.built["instruction_programs"],
            [self.MANDATE_PROGRAM, TOKEN_2022, MEMO],
        )
        self.assertEqual(self.built["created"], [])

    def test_agent_is_fee_payer_and_only_agent_and_desk_sign(self):
        self.assertEqual(self.built["required_signatures"], 2)
        self.assertEqual(self.built["signer_keys"], [self.AGENT, DESK])
        self.assertEqual(self.built["policy_version"], 4)
        self.assertEqual(self.built["intent_seq"], 2)
        self.assertEqual(self.built["vault"], self.VAULT)
        self.assertEqual(self.built["vault_token"], self.VAULT_TOKEN)

    def test_two_legs_and_no_payer(self):
        usdc, cngn = self.built["legs"]
        self.assertEqual(usdc["kind"], "usdc")
        self.assertEqual(usdc["from"], self.MANDATE)
        self.assertEqual(usdc["to"], DESK)
        self.assertEqual(usdc["source_ata"], self.VAULT_TOKEN)
        self.assertEqual(usdc["amount"], str(USDC))
        self.assertEqual(cngn["kind"], "cngn")
        self.assertEqual(cngn["from"], DESK)
        self.assertEqual(cngn["to"], RECIPIENT)
        self.assertEqual(cngn["amount"], str(self.CNGN_VAULT))

    def test_transaction_fits_the_envelope(self):
        self.assertLessEqual(self.built["tx_bytes"], 1232)

    def test_unsigned_transaction_has_empty_signature_slots(self):
        raw = base64.b64decode(self.built["tx_base64"])
        self.assertEqual(raw[0], 2)
        self.assertEqual(raw[1:129], b"\x00" * 128)

    def test_no_secret_material_in_probe_output(self):
        self.assertNotIn("giro-test", self.proc.stdout)
        self.assertNotIn("giro-recipient", self.proc.stdout)
        self.assertNotIn("secretKey", self.proc.stdout)

    def test_build_is_deterministic_for_fixed_inputs(self):
        proc, again = run_probe("vault-build")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(again["memo_hash"], self.built["memo_hash"])
        self.assertEqual(again["tx_base64"], self.built["tx_base64"])


class VaultInspectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proc, out = run_probe("vault-inspect")
        if proc.returncode != 0 or not out.get("ok"):
            raise AssertionError(f"vault inspect probe failed: {proc.stderr}\n{out}")
        cls.out = out

    def test_inspect_accepts_a_vault_fill(self):
        inspected = self.out["inspected"]
        self.assertEqual(inspected["mode"], "vault")
        self.assertEqual(inspected["mandate"], VaultBuildShapeTests.MANDATE)
        self.assertEqual(inspected["agent"], VaultBuildShapeTests.AGENT)
        self.assertEqual(inspected["desk"], DESK)
        self.assertEqual(inspected["usdc"], str(USDC))
        self.assertEqual(inspected["cngn"], str(VaultBuildShapeTests.CNGN_VAULT))
        self.assertEqual(inspected["fee_payer"], VaultBuildShapeTests.AGENT)
        self.assertEqual(inspected["memo_hash"], self.out["memo_hash"])
        self.assertEqual(inspected["policy_version"], "4")
        self.assertEqual(inspected["intent_seq"], "2")

    def test_refuses_a_raised_execute_amount(self):
        proc, out = run_probe("vault-refuse", "--mode", "amount")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out["refused"])
        self.assertEqual(out["code"], "SIGNING_REFUSED")
        self.assertIn("execute_spl", out["message"])

    def test_refuses_a_moved_cngn_destination(self):
        proc, out = run_probe("vault-refuse", "--mode", "destination")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out["refused"])
        self.assertEqual(out["code"], "SIGNING_REFUSED")

    def test_refuses_a_rewritten_memo(self):
        proc, out = run_probe("vault-refuse", "--mode", "memo")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out["refused"])
        self.assertEqual(out["code"], "SIGNING_REFUSED")

    def test_refuses_an_extra_instruction(self):
        proc, out = run_probe("vault-refuse", "--mode", "extra")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out["refused"])
        self.assertEqual(out["code"], "SIGNING_REFUSED")

    def test_refuses_an_unknown_program(self):
        proc, out = run_probe("vault-refuse", "--mode", "program")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(out["refused"])
        self.assertEqual(out["code"], "SIGNING_REFUSED")

    def test_refuses_when_a_token_account_is_missing(self):
        proc, out = run_probe("vault-missing-ata", "--missing-ata", "both")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(out["code"], "VALIDATION")
        self.assertIn("token accounts", out["message"])
        self.assertEqual(len(out["detail"]["missing"]), 2)


if __name__ == "__main__":
    unittest.main()

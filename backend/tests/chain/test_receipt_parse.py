"""Receipt parsing against a real confirmed devnet fill (offline fixture).

The fixture is the jsonParsed form of
2xCtrFx3eG7XpoHUJEWGrtuWgM4esfbGTUSG3N3PCLB4TP4hUG2jYm7P8bModFQydhHQiiv4dwSPi2vtFWeXsTZ9
(fetched once; no network at test time).
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
PROBE = HERE / "fill_probe.mjs"
FIXTURE = HERE / "fixtures" / "parsed_fill_ok.json"

TXID = "2xCtrFx3eG7XpoHUJEWGrtuWgM4esfbGTUSG3N3PCLB4TP4hUG2jYm7P8bModFQydhHQiiv4dwSPi2vtFWeXsTZ9"
MEMO_HASH = "1fa0413be928f66d4865447242058837b40615495368fae7715419fca6ef79d5"
SLOT = 527_197_235


def run_parse(path):
    proc = subprocess.run(
        [shutil.which("node"), str(PROBE), "parse", "--file", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(REPO_ROOT),
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    payload = json.loads(lines[-1]) if lines else {}
    return proc, payload


def load_fixture():
    with FIXTURE.open("r", encoding="utf8") as handle:
        return json.load(handle)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ReceiptParseTests(unittest.TestCase):
    def test_fixture_exists(self):
        self.assertTrue(FIXTURE.exists(), FIXTURE)

    def test_parses_the_confirmed_fill(self):
        proc, parsed = run_parse(FIXTURE)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(parsed["ok"], parsed)
        self.assertEqual(parsed["slot"], SLOT)
        self.assertEqual(parsed["txid"], TXID)
        self.assertEqual(parsed["memo_hash"], MEMO_HASH)
        self.assertEqual(parsed["recomputed_hash"], MEMO_HASH)
        self.assertIsNone(parsed["err"])
        self.assertEqual(parsed["memo_count"], 1)

    def test_memo_binds_both_legs(self):
        proc, parsed = run_parse(FIXTURE)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        memo = parsed["memo_json"]
        self.assertEqual(memo["v"], 1)
        self.assertEqual(memo["kind"], "usdc-cngn-fill")
        self.assertEqual(memo["usdc"], "5000000")
        self.assertEqual(memo["cngn"], "7000000000")
        self.assertEqual(memo["payer"], "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3")
        self.assertEqual(memo["desk"], "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u")
        self.assertEqual(memo["recipient"], "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv")

    def test_legs_are_parsed_with_amounts_and_atas(self):
        proc, parsed = run_parse(FIXTURE)
        legs = parsed["legs"]
        self.assertEqual(len(legs), 2)
        self.assertEqual([leg["kind"] for leg in legs], ["usdc", "cngn"])
        usdc, cngn = legs
        self.assertEqual(usdc["amount"], "5000000")
        self.assertEqual(usdc["decimals"], 6)
        self.assertEqual(usdc["from"], "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3")
        self.assertEqual(usdc["to"], "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u")
        self.assertEqual(cngn["amount"], "7000000000")
        self.assertEqual(cngn["decimals"], 6)
        self.assertEqual(cngn["to"], "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv")
        self.assertNotEqual(cngn["source_ata"], cngn["dest_ata"])

    def test_all_checks_pass(self):
        proc, parsed = run_parse(FIXTURE)
        checks = parsed["checks"]
        self.assertIs(checks["memo_ok"], True)
        self.assertIs(checks["usdc_leg_ok"], True)
        self.assertIs(checks["cngn_leg_ok"], True)
        self.assertIs(checks["amounts_ok"], True)
        self.assertIs(checks["ata_ok"], True)
        self.assertIs(checks["err_ok"], True)

    def test_memo_hash_is_sha256_computed_in_python(self):
        proc, parsed = run_parse(FIXTURE)
        expected = hashlib.sha256(parsed["memo"].encode("utf8")).hexdigest()
        self.assertEqual(parsed["memo_hash"], expected)
        self.assertEqual(expected, MEMO_HASH)

    def test_a_changed_payout_amount_fails_amounts_ok(self):
        fixture = load_fixture()
        changed = False
        for ix in fixture["transaction"]["message"]["instructions"]:
            parsed = ix.get("parsed")
            if isinstance(parsed, dict) and parsed.get("type") == "transferChecked":
                if parsed["info"]["mint"].startswith("HfJW"):
                    parsed["info"]["tokenAmount"]["amount"] = "7000000001"
                    changed = True
        self.assertTrue(changed, "fixture has no cNGN transfer to tamper with")

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(fixture, handle)
            path = pathlib.Path(handle.name)
        try:
            proc, out = run_parse(path)
        finally:
            path.unlink(missing_ok=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(out["ok"])
        self.assertIs(out["checks"]["amounts_ok"], False)
        self.assertIs(out["checks"]["usdc_leg_ok"], True)
        self.assertIs(out["checks"]["cngn_leg_ok"], True)
        self.assertEqual(out["legs"][1]["amount"], "7000000001")

    def test_a_missing_memo_is_refused(self):
        fixture = load_fixture()
        fixture["transaction"]["message"]["instructions"] = [
            ix
            for ix in fixture["transaction"]["message"]["instructions"]
            if not (isinstance(ix.get("parsed"), str) and ix["parsed"].startswith("{"))
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(fixture, handle)
            path = pathlib.Path(handle.name)
        try:
            proc, out = run_parse(path)
        finally:
            path.unlink(missing_ok=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "VALIDATION")
        self.assertIn("memo", out["message"])

    def test_a_non_json_memo_is_refused(self):
        fixture = load_fixture()
        for ix in fixture["transaction"]["message"]["instructions"]:
            if isinstance(ix.get("parsed"), str) and ix["parsed"].startswith("{"):
                ix["parsed"] = "not json"
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(fixture, handle)
            path = pathlib.Path(handle.name)
        try:
            proc, out = run_parse(path)
        finally:
            path.unlink(missing_ok=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(out["code"], "VALIDATION")


if __name__ == "__main__":
    unittest.main()

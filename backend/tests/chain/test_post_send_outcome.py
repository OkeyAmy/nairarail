"""Post-send outcome: a sent-but-unconfirmed fill must never look retryable.

The regression this guards: `submit-fill` sent and confirmed a transaction, then
failed reading a token-account balance and returned 502 CHAIN_ERROR with no
txid. The API marked the payout failed while the payer's USDC had moved.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
PROBE = HERE / "fill_probe.mjs"
TXID = "5" * 88


def run_post_send(mode):
    proc = subprocess.run(
        [shutil.which("node"), str(PROBE), "post-send", "--mode", mode],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(REPO_ROOT),
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    payload = json.loads(lines[-1]) if lines else {}
    return proc, payload


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PostSendOutcomeTests(unittest.TestCase):
    def test_balance_read_failure_is_unknown_with_a_txid(self):
        proc, out = run_post_send("read")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        envelope = out["envelope"]
        self.assertFalse(envelope["ok"])
        self.assertEqual(envelope["code"], "UNKNOWN_OUTCOME")
        self.assertEqual(envelope["status"], "unknown")
        self.assertEqual(envelope["txid"], TXID)
        self.assertEqual(envelope["detail"]["txid"], TXID)
        self.assertIn("token account", envelope["message"])
        self.assertEqual(envelope["cluster"], "devnet")
        self.assertIn(TXID, envelope["explorer"])

    def test_confirmation_timeout_is_unknown_with_a_txid(self):
        proc, out = run_post_send("timeout")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        envelope = out["envelope"]
        self.assertEqual(envelope["code"], "UNKNOWN_OUTCOME")
        self.assertEqual(envelope["status"], "unknown")
        self.assertEqual(envelope["txid"], TXID)
        self.assertIs(envelope["detail"]["expired"], False)

    def test_confirmed_on_chain_error_is_failed_with_a_txid(self):
        proc, out = run_post_send("onchain")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        envelope = out["envelope"]
        self.assertEqual(envelope["code"], "CHAIN_ERROR")
        self.assertEqual(envelope["status"], "failed")
        self.assertEqual(envelope["txid"], TXID)
        self.assertIn("err", envelope["detail"])
        self.assertIn("InstructionError", envelope["detail"]["err"])


if __name__ == "__main__":
    unittest.main()

"""Optional live vault test.

Runs only when the operator explicitly opts in:

    NR_E2E=1 \
    NR_E2E_PAYER=<owner wallet> \
    NR_E2E_PAYEE=<saved payee id> \
    NR_E2E_AMOUNT_USDC=0.1 \
    python -m pytest backend/tests/agent/test_live.py -q

The chain adapter must be running in vault mode (``NR_AGENT_MODE=vault``, a
funded mandate vault, the desk USDC ATA and the recipient cNGN ATA). This test
uses the real model, the real SQLite store and devnet. It is skipped by default
and must never be used against mainnet.
"""

from __future__ import annotations

import os

import pytest

from backend.agent.loop import run_once

pytestmark = pytest.mark.skipif(
    os.environ.get("NR_E2E") != "1",
    reason="live devnet test: set NR_E2E=1 to opt in",
)


def test_live_vault_payout():
    payer = os.environ.get("NR_E2E_PAYER", "").strip()
    payee = os.environ.get("NR_E2E_PAYEE", "").strip()
    amount = os.environ.get("NR_E2E_AMOUNT_USDC", "0.1").strip()
    if not payer or not payee:
        pytest.skip("NR_E2E_PAYER and NR_E2E_PAYEE are required")

    result = run_once(payer=payer, payee_id=payee, amount_in_usdc=amount)

    # A hold is a valid, safe outcome (rate, cap, approval, desk inventory).
    # A payment must carry a real txid.
    assert result.action in {"paid", "held", "unknown"}
    if result.action == "paid":
        assert result.txid
        assert len(result.txid) >= 64
    if result.action == "unknown":
        assert result.txid or result.reason == "UNKNOWN_OUTCOME"

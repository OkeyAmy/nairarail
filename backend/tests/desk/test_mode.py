"""Agent mode selection: payer (default) vs vault, end to end through the desk."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from desk_support import (  # noqa: E402
    AMOUNT_IN,
    AMOUNT_OUT,
    PAYER,
    RECIPIENT,
    FakeChain,
    make_desk,
)

from backend.chain.client import ChainError  # noqa: E402
from backend.desk import DeskConfig, DeskError  # noqa: E402


class ModeTests(unittest.TestCase):
    def test_default_mode_is_payer(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(chain.build_calls[0]["mode"], "payer")
        self.assertEqual(built["mode"], "payer")

    def test_build_passes_an_explicit_vault_mode(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote, mode="vault")
        self.assertEqual(chain.build_calls[0]["mode"], "vault")
        self.assertEqual(built["mode"], "vault")

    def test_configured_vault_mode_is_the_default(self):
        chain = FakeChain()
        desk = make_desk(chain, agent_mode="vault")
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote)
        self.assertEqual(chain.build_calls[0]["mode"], "vault")
        self.assertEqual(built["mode"], "vault")

    def test_submit_passes_the_mode(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote, mode="vault")
        result = desk.submit(built["tx_base64"], mode="vault")
        self.assertEqual(chain.submit_calls[0]["mode"], "vault")
        self.assertIs(chain.submit_calls[0]["sign_payer"], False)
        self.assertEqual(result["mode"], "vault")

    def test_vault_mode_refuses_sign_payer(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        built = desk.build(PAYER, RECIPIENT, quote, mode="vault")
        with self.assertRaises(DeskError) as ctx:
            desk.submit(built["tx_base64"], sign_payer=True, mode="vault")
        self.assertEqual(ctx.exception.code, "VALIDATION")
        self.assertEqual(chain.submit_calls, [])

    def test_invalid_mode_is_rejected_before_the_chain(self):
        chain = FakeChain()
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        for bad in ("agent", "", 1, True):
            with self.assertRaises(DeskError, msg=repr(bad)) as ctx:
                desk.build(PAYER, RECIPIENT, quote, mode=bad)
            self.assertEqual(ctx.exception.code, "VALIDATION")
        self.assertEqual(chain.build_calls, [])

    def test_state_reports_agent_mode(self):
        self.assertEqual(make_desk().state()["agent_mode"], "payer")
        self.assertEqual(make_desk(agent_mode="vault").state()["agent_mode"], "vault")

    def test_vault_not_configured_passes_through(self):
        chain = FakeChain()
        chain.build_error = ChainError(
            "VAULT_NOT_CONFIGURED", "vault mode is not configured"
        )
        desk = make_desk(chain)
        quote = desk.quote(AMOUNT_IN)
        with self.assertRaises(DeskError) as ctx:
            desk.build(PAYER, RECIPIENT, quote, mode="vault")
        self.assertEqual(ctx.exception.code, "VAULT_NOT_CONFIGURED")


class ConfigTests(unittest.TestCase):
    def test_env_selects_vault_mode(self):
        config = DeskConfig.from_env({"NR_AGENT_MODE": "vault"})
        self.assertEqual(config.agent_mode, "vault")

    def test_env_default_is_payer(self):
        self.assertEqual(DeskConfig.from_env({}).agent_mode, "payer")

    def test_env_rejects_an_unknown_mode(self):
        with self.assertRaises(DeskError) as ctx:
            DeskConfig.from_env({"NR_AGENT_MODE": "signer"})
        self.assertEqual(ctx.exception.code, "VALIDATION")

    def test_direct_config_rejects_an_unknown_mode(self):
        with self.assertRaises(DeskError):
            DeskConfig(agent_mode="signer")


if __name__ == "__main__":
    unittest.main()

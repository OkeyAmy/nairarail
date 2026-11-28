"""Config defaults and env parsing, including the rate-source knobs."""

from __future__ import annotations

import pytest

from backend.config import Config, ConfigError


def test_defaults_match_the_contract():
    config = Config()
    assert config.cluster == "devnet"
    assert config.rate_ngn_per_usd == 1400
    assert config.rate_micro == 1_400_000_000
    assert config.rate_source == "jupiter"
    assert config.rate_ttl_s == 30
    assert config.rate_max_stale_s == 300
    assert config.max_payout_usdc == 5_000_000
    assert config.weekly_cap_usdc == 20_000_000
    assert config.dev_mode is False
    assert config.allow_dev_auth is False
    assert config.bot_internal_token == ""
    assert config.chain_url == "http://127.0.0.1:8791"


def test_rate_source_is_configurable():
    config = Config.from_env(
        {
            "NR_RATE_SOURCE": "fixed",
            "NR_RATE_TTL_S": "45",
            "NR_RATE_MAX_STALE_S": "600",
        }
    )
    assert config.rate_source == "fixed"
    assert config.rate_ttl_s == 45
    assert config.rate_max_stale_s == 600


def test_dev_auth_defaults_off():
    config = Config.from_env({})
    assert config.dev_mode is False
    assert config.allow_dev_auth is False

    enabled = Config.from_env({"NR_DEV_MODE": "1", "NR_ALLOW_DEV_AUTH": "1"})
    assert enabled.dev_mode is True
    assert enabled.allow_dev_auth is True


def test_bot_token_is_redacted_in_diagnostics():
    token = "do-not-print-this-token"
    config = Config(bot_internal_token=token)
    assert config.bot_internal_token == token
    diagnostics = config.as_dict()
    assert diagnostics["bot_internal_token"] == "<redacted>"
    assert token not in str(diagnostics)
    assert token not in repr(config)


def test_invalid_rate_source_is_rejected():
    with pytest.raises(ConfigError):
        Config(rate_source="coingecko")
    with pytest.raises(ConfigError):
        Config.from_env({"NR_RATE_SOURCE": "coingecko"})


def test_chain_url_follows_port_when_unset():
    config = Config.from_env({"NR_CHAIN_PORT": "9999"})
    assert config.chain_port == 9999
    assert config.chain_url == "http://127.0.0.1:9999"

    explicit = Config.from_env(
        {"NR_CHAIN_PORT": "9999", "NR_CHAIN_URL": "http://127.0.0.1:1234"}
    )
    assert explicit.chain_url == "http://127.0.0.1:1234"


def test_non_devnet_with_dev_mode_fails_closed():
    with pytest.raises(ConfigError):
        Config(cluster="mainnet", dev_mode=True)

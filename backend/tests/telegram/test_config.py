from __future__ import annotations

import pytest

from backend.telegram.__main__ import main
from backend.telegram.config import TelegramConfig, TelegramConfigError


def test_config_reads_token_and_username_from_env_only():
    config = TelegramConfig.from_env(
        {
            "NR_TELEGRAM_BOT_TOKEN": "env-token-value",
            "NR_TELEGRAM_BOT_USERNAME": "@NairaRail_bot",
            "NR_API_URL": "http://127.0.0.1:8790/",
            "NR_PUBLIC_URL": "https://rail.example/",
            "NR_DEV_MODE": "1",
        },
        require_token=True,
    )

    assert config.bot_token == "env-token-value"
    assert config.bot_username == "NairaRail_bot"
    assert config.api_url == "http://127.0.0.1:8790"
    assert config.public_url == "https://rail.example"
    assert config.receipt_url("rcpt_1") == "https://rail.example/r/rcpt_1"
    assert "env-token-value" not in repr(config)


def test_missing_token_is_a_clear_config_error():
    with pytest.raises(TelegramConfigError) as caught:
        TelegramConfig.from_env({}, require_token=True)

    message = str(caught.value)
    assert "NR_TELEGRAM_BOT_TOKEN" in message
    assert "BotFather" in message


def test_main_exits_cleanly_without_a_token(capsys):
    code = main([], environ={})
    captured = capsys.readouterr()

    assert code == 2
    assert "NR_TELEGRAM_BOT_TOKEN" in captured.err
    assert "Traceback" not in captured.err
    assert "bot-token" not in captured.out
    assert "bot-token" not in captured.err


def test_public_url_defaults_to_the_api_url():
    config = TelegramConfig.from_env(
        {"NR_TELEGRAM_BOT_TOKEN": "t", "NR_API_URL": "http://127.0.0.1:9999"},
        require_token=True,
    )
    assert config.public_url == "http://127.0.0.1:9999"


def test_rate_stale_window_comes_from_env_and_is_not_a_rate():
    config = TelegramConfig.from_env(
        {"NR_TELEGRAM_BOT_TOKEN": "t", "NR_RATE_STALE_SECONDS": "30"},
        require_token=True,
    )
    assert config.rate_stale_seconds == 30


def test_invalid_stale_window_is_rejected():
    with pytest.raises(TelegramConfigError):
        TelegramConfig(
            bot_token="t",
            rate_stale_seconds=0,
        )


def test_link_settings_are_read_from_env_and_the_secret_stays_hidden():
    config = TelegramConfig.from_env(
        {
            "NR_TELEGRAM_BOT_TOKEN": "bot-token-value",
            "NR_BOT_INTERNAL_TOKEN": "internal-secret-value",
            "NR_API_URL": "http://127.0.0.1:8790",
            "NR_PUBLIC_URL": "https://rail.example",
            "NR_TELEGRAM_APPROVALS": "1",
            "NR_RATE_SOURCE": "GET /v1/config",
            "NR_LINK_CODE_TTL_SECONDS": "120",
            "NR_TELEGRAM_RECEIPTS_LIMIT": "3",
        },
        require_token=True,
    )

    assert config.bot_internal_token == "internal-secret-value"
    assert config.link_api_url == "http://127.0.0.1:8790"
    assert config.approvals_enabled is True
    assert config.rate_source == "GET /v1/config"
    assert config.connect_ttl_seconds == 120
    assert config.receipts_limit == 3
    assert config.link_url("A1B2C3") == "https://rail.example/link?code=A1B2C3"
    assert "internal-secret-value" not in repr(config)
    assert "bot-token-value" not in repr(config)


def test_link_api_defaults_to_the_api_url_and_approvals_are_off():
    config = TelegramConfig.from_env(
        {"NR_TELEGRAM_BOT_TOKEN": "t"}, require_token=True
    )

    assert config.link_api_url == "http://127.0.0.1:8790"
    assert config.approvals_enabled is False
    assert config.rate_source == "desk"
    assert config.connect_ttl_seconds == 600

"""``python -m backend.telegram`` — start the NairaRail Telegram bot.

Exits with status 2 and a clear message when ``NR_TELEGRAM_BOT_TOKEN`` is
missing. Never prints the token.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from typing import Mapping, Sequence

from .bot import TelegramBot
from .client import BotClient
from .config import TelegramConfig, TelegramConfigError
from .handlers import HttpApiClient, TelegramApp
from .store import TelegramStore

log = logging.getLogger("nairarail.telegram.watch")


def run_pending_watcher(app: TelegramApp, *, interval: float = 8.0) -> None:
    """Background loop: tell the chat when a signed payout settles.

    The web app signs and submits; the bot only handed out the link. This
    thread closes that loop without the API needing the bot token.
    """

    while True:
        try:
            app.poll_pending_signs()
        except Exception:  # noqa: BLE001 - keep the watcher alive
            log.exception("pending payout watcher failed")
        time.sleep(max(2.0, interval))


def build_bot(config: TelegramConfig) -> tuple[TelegramBot, HttpApiClient, TelegramStore]:
    store = TelegramStore(config.db_path)
    bot_client = BotClient(
        config.bot_token, timeout=config.request_timeout
    )
    api = HttpApiClient(
        config.api_url,
        bot_token=config.bot_internal_token,
        timeout=config.api_timeout,
    )
    app = TelegramApp(bot_client, store, api, config)
    bot = TelegramBot(bot_client, app, config)
    return bot, api, store


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.telegram",
        description="NairaRail Telegram bot (devnet).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="fetch one batch of updates and exit (smoke test)",
    )
    parser.add_argument(
        "--no-commands",
        action="store_true",
        help="do not call setMyCommands on startup",
    )
    args = parser.parse_args(argv)

    try:
        config = TelegramConfig.from_env(environ, require_token=True)
    except TelegramConfigError as exc:
        print(f"nairarail-telegram: {exc}", file=sys.stderr)
        return 2

    bot, api, store = build_bot(config)
    try:
        if args.once:
            next_offset = bot.poll_once(register=not args.no_commands)
            print(
                "nairarail-telegram: "
                f"@{config.bot_username} polled once, next offset={next_offset}"
            )
            return 0
        print(
            f"nairarail-telegram: starting @{config.bot_username} "
            f"(api={config.api_url})"
        )
        interval = float(os.environ.get("NR_TELEGRAM_WATCH_SECONDS", "8") or 8)
        print(
            "nairarail-telegram: "
            f"watching signed payouts every {max(2.0, interval):.0f}s",
            flush=True,
        )
        threading.Thread(
            target=run_pending_watcher,
            args=(bot.app,),
            kwargs={"interval": interval},
            daemon=True,
            name="pending-signs",
        ).start()
        bot.run_forever(register=not args.no_commands)
        return 0
    except KeyboardInterrupt:
        bot.stop()
        return 0
    finally:
        api.close()
        bot.app.close()
        bot.client.close()
        store.close()


if __name__ == "__main__":  # pragma: no cover - module entry
    raise SystemExit(main())

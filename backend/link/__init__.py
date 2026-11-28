"""Wallet link flow for the Telegram bot (B9).

A Telegram user asks the bot for a link. The bot calls ``POST /v1/link/code``
with its internal token and sends the returned URL to the chat. The user opens
``/link?code=...``, connects Phantom/Solflare, signs a short message, and the
server verifies the Ed25519 signature before binding the wallet.

    from backend.link import install
    install(app)  # adds the router once; idempotent

The public surface is deliberately small:

* ``LinkStore``  -- the two SQLite tables in ``NR_DB``.
* ``LinkService`` -- codes, expiry, message parsing, signature verification.
* ``router`` / ``install`` -- FastAPI wiring.
"""

from __future__ import annotations

from .router import install, router
from .service import (
    CODE_ALPHABET,
    CODE_LENGTH,
    DEFAULT_TTL_SECONDS,
    LinkError,
    LinkService,
    build_message,
    parse_message,
)
from .store import LinkCode, LinkStore, get_store

__all__ = [
    "CODE_ALPHABET",
    "CODE_LENGTH",
    "DEFAULT_TTL_SECONDS",
    "LinkCode",
    "LinkError",
    "LinkService",
    "LinkStore",
    "build_message",
    "get_store",
    "install",
    "parse_message",
    "router",
]

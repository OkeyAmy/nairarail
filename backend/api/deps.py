"""FastAPI dependencies.

The app object carries its collaborators on ``app.state`` so tests can build an
isolated app with a temp database and fake ports without monkeypatching imports.

Authentication is deliberately strict:

* bearer tokens from ``/v1/auth/nonce`` + ``/v1/auth/verify`` are the web flow;
* ``X-Dev-Payer`` is only accepted for local dev and only when both the dev
  flags are on, the cluster is devnet, and the client is loopback;
* bot calls need the shared bot token plus a wallet already linked to the
  Telegram user. A typed wallet alone never authorizes a spend.
"""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Header, Request

from ..config import Config
from ..core.auth import AuthService, validate_wallet
from ..core.errors import AUTH, DEV_AUTH_DISABLED, NairaError
from ..core.ports import ChainPort, DeskPort
from ..core.store import Store

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def get_config(request: Request) -> Config:
    return request.app.state.config


def get_store(request: Request) -> Store:
    return request.app.state.store


def get_auth(request: Request) -> AuthService:
    return request.app.state.auth


def get_desk(request: Request) -> DeskPort:
    return request.app.state.desk


def get_chain(request: Request) -> ChainPort:
    return request.app.state.chain


def is_loopback(request: Request) -> bool:
    client = request.client
    if client is None or not client.host:
        return False
    # A forwarding header means the socket peer is a proxy, not the caller.
    if request.headers.get("x-forwarded-for") or request.headers.get("forwarded"):
        return False
    host = client.host.strip().lower()
    # Normalise IPv4-mapped IPv6 loopback such as ``::ffff:127.0.0.1``.
    if host.startswith("::ffff:"):
        host = host.removeprefix("::ffff:")
    return host in LOOPBACK_HOSTS


def local_dev_auth_allowed(request: Request, config: Config) -> bool:
    """All gates required for the dev payer header."""

    return (
        bool(config.allow_dev_auth)
        and config.cluster == "devnet"
        and is_loopback(request)
    )


def require_dev_auth(request: Request, config: Config) -> None:
    """Refuse auto-submit unless the local-dev gates are all open."""

    if local_dev_auth_allowed(request, config):
        return
    raise NairaError(
        DEV_AUTH_DISABLED,
        "dev auth is disabled; auto-submit requires local dev",
        status=403,
        detail={
            "allow_dev_auth": bool(config.allow_dev_auth),
            "cluster": config.cluster,
            "loopback": is_loopback(request),
        },
    )


def _bot_payer(request: Request, config: Config, store: Store) -> str | None:
    """Resolve the bot service identity, or ``None`` when no bot headers."""

    token = request.headers.get("x-bot-token")
    telegram_user = request.headers.get("x-telegram-user")
    payer_header = request.headers.get("x-payer")

    if token is None and telegram_user is None and payer_header is None:
        return None
    if not token or not telegram_user or not payer_header:
        raise NairaError(AUTH, "bot authentication headers are incomplete", status=403)

    configured = config.bot_internal_token
    try:
        token_matches = bool(configured) and hmac.compare_digest(token, configured)
    except TypeError:
        token_matches = False
    if not token_matches:
        # Never echo the presented token or the configured one.
        raise NairaError(AUTH, "bot authentication failed", status=403)

    user_id = telegram_user.strip()
    if not user_id.isdigit():
        raise NairaError(AUTH, "bot authentication failed", status=403)

    wallet = validate_wallet(payer_header, field="X-Payer")
    linked_wallet = store.wallet_links.wallet_for_telegram(user_id)
    if linked_wallet is None or linked_wallet != wallet:
        raise NairaError(
            AUTH,
            "wallet is not linked to this Telegram user",
            status=403,
        )
    return wallet


def get_payer(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_bot_token: Annotated[str | None, Header(alias="X-Bot-Token")] = None,
    x_telegram_user: Annotated[str | None, Header(alias="X-Telegram-User")] = None,
    x_payer: Annotated[str | None, Header(alias="X-Payer")] = None,
    x_dev_payer: Annotated[str | None, Header(alias="X-Dev-Payer")] = None,
) -> str:
    """Resolve the caller from a bearer token, bot service headers, or local dev."""

    config: Config = request.app.state.config
    auth: AuthService = request.app.state.auth
    store: Store = request.app.state.store

    # 1. Real web session.
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise NairaError(AUTH, "authorization must be 'Bearer <token>'")
        return auth.authenticate(token.strip())

    # 2. Bot service identity: token + linked wallet, never a typed wallet alone.
    bot_payer = _bot_payer(request, config, store)
    if bot_payer is not None:
        return bot_payer

    # 3. Local dev header, only with every gate open.
    if x_dev_payer is not None:
        if not local_dev_auth_allowed(request, config):
            raise NairaError(
                AUTH, "dev payer authentication is disabled", status=403
            )
        return validate_wallet(x_dev_payer, field="X-Dev-Payer")

    raise NairaError(AUTH, "authentication required")


def same_payer_or_dev(payer: str, requested: str, config: Config) -> str:
    """A caller may only read its own payer, regardless of auth mode."""

    requested = validate_wallet(requested)
    if requested != payer:
        raise NairaError(AUTH, "not authorized for this wallet", status=403)
    return requested


__all__ = [
    "LOOPBACK_HOSTS",
    "get_auth",
    "get_chain",
    "get_config",
    "get_desk",
    "get_payer",
    "get_store",
    "is_loopback",
    "local_dev_auth_allowed",
    "require_dev_auth",
    "same_payer_or_dev",
]

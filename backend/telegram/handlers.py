"""Command and callback handlers for the NairaRail Telegram bot.

The bot is a thin client of the HTTP API in ``backend/INTERFACE.md`` §4. All
state that matters (quotes, payouts, receipts) lives server-side; this module
keeps a small in-memory cache only so a callback can re-quote the same payee and
reject a quote that belongs to someone else's chat.

Wallet linking is two-layered:

* ``/connect`` asks B9's link service for a single-use code and shows a button
  to ``NR_PUBLIC_URL/link?code=…``. The wallet signs there; the bot only polls
  ``/v1/link/status`` and binds the returned address to the Telegram user.
* There is no typed-address path: a wallet can only be linked by a signature on
  the web page. Typing an address never authorises spending.

Security boundaries:

* every money command needs a linked wallet;
* a callback only acts on a quote created by the same Telegram user;
* ``/pause`` blocks new quotes from this chat;
* the bot never sees a private key and never signs anything.
"""

from __future__ import annotations

import re
import secrets
import threading
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

import httpx

from . import format as fmt
from .client import BotClient, TelegramError
from .config import TelegramConfig
from .store import TelegramStore

BASE58_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

MAX_PAYDAY_PAYEES = 10
QUOTE_CACHE_LIMIT = 500


class ApiError(RuntimeError):
    """A typed failure returned by the NairaRail API (or a transport failure)."""

    def __init__(self, code: str, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"ApiError(code={self.code!r}, status={self.status!r}, message={self.message!r})"


class ApiClient(Protocol):
    """The subset of the NairaRail API the bot needs.

    Every call carries the chat identity (``telegram_user_id``) and, when a
    wallet is linked, the payer wallet. The HTTP client turns those into
    ``X-Telegram-User`` and ``X-Payer``; the bot token authenticates the bot.
    """

    def config(self, *, telegram_user_id: int | None = None) -> Mapping[str, Any]:
        ...

    def desk_state(
        self,
        *,
        payer: str | None = None,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        ...

    def rate(self, *, telegram_user_id: int | None = None) -> Mapping[str, Any]:
        ...

    def list_payees(
        self, payer: str, *, telegram_user_id: int | None = None
    ) -> Any:
        ...

    def create_payee(
        self,
        payer: str,
        name: str,
        wallet: str,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        ...

    def create_quote(
        self,
        payer: str,
        payee_id: str,
        amount_in_usdc: int,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        ...

    def create_payout(
        self,
        payer: str,
        quote_id: str,
        *,
        auto_submit: bool = False,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        ...

    def list_payouts(
        self, payer: str, *, telegram_user_id: int | None = None
    ) -> Any:
        ...

    def get_rules(self, payer: str, *, telegram_user_id: int | None = None) -> Any:
        ...

    def chat(
        self,
        payer: str,
        message: str,
        *,
        conversation_id: str | None = None,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        ...

    def vault_status(
        self, *, telegram_user_id: int | None = None
    ) -> Mapping[str, Any]:
        ...

    def vault_pay(
        self,
        payer: str,
        payee_id: str,
        amount_in_usdc: int,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        ...

    def create_rule(
        self,
        payer: str,
        proposal: Mapping[str, Any],
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        ...

    def set_rule_active(
        self,
        payer: str,
        *,
        paused: bool,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        ...

    def approve_payout(
        self, payer: str, payout_id: str, *, telegram_user_id: int | None = None
    ) -> Mapping[str, Any]:
        ...


class HttpApiClient:
    """Real ``httpx`` implementation of :class:`ApiClient`.

    Authentication is bot-level and wallet-level in one request:

    * ``X-Bot-Token`` — the shared bot secret (env only, never printed);
    * ``X-Telegram-User`` — the Telegram chat asking;
    * ``X-Payer`` — the wallet linked to that chat, when there is one.

    There is no ``X-Dev-Payer`` fallback: a typed address is not a credential.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8790",
        *,
        bot_token: str = "",
        timeout: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._bot_token = bot_token
        self._client = http_client or httpx.Client(timeout=timeout)
        self._owns_client = http_client is None

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return (
            f"HttpApiClient(base_url={self.base_url!r}, "
            f"token={'set' if self._bot_token else 'unset'})"
        )

    def _headers(
        self, payer: str | None, telegram_user_id: int | None
    ) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._bot_token:
            headers["X-Bot-Token"] = self._bot_token
        if telegram_user_id is not None:
            headers["X-Telegram-User"] = str(int(telegram_user_id))
        if payer:
            headers["X-Payer"] = str(payer)
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        payer: str | None = None,
        telegram_user_id: int | None = None,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        try:
            response = self._client.request(
                method,
                url,
                params=dict(params or {}),
                json=dict(body) if body is not None else None,
                headers=self._headers(payer, telegram_user_id),
            )
        except httpx.HTTPError as exc:
            raise ApiError(
                "CHAIN_UNAVAILABLE", f"NairaRail API is unreachable: {exc}"
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                "CHAIN_UNAVAILABLE",
                f"NairaRail API returned non-JSON (HTTP {response.status_code})",
                status=response.status_code,
            ) from exc

        if isinstance(payload, Mapping) and payload.get("ok") is False:
            raise ApiError(
                str(payload.get("code") or "VALIDATION"),
                str(payload.get("message") or "request failed"),
                status=response.status_code,
            )
        if response.status_code >= 400:
            code = "VALIDATION" if response.status_code < 500 else "CHAIN_UNAVAILABLE"
            raise ApiError(
                code,
                f"NairaRail API returned HTTP {response.status_code}",
                status=response.status_code,
            )
        return payload

    # ------------------------------------------------------------- endpoints
    def config(self, *, telegram_user_id: int | None = None) -> Mapping[str, Any]:
        return dict(
            self._request(
                "GET", "/v1/config", telegram_user_id=telegram_user_id
            )
            or {}
        )

    def desk_state(
        self,
        *,
        payer: str | None = None,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        return dict(
            self._request(
                "GET",
                "/v1/desk/state",
                payer=payer,
                telegram_user_id=telegram_user_id,
            )
            or {}
        )

    def rate(self, *, telegram_user_id: int | None = None) -> Mapping[str, Any]:
        """Public live rate: ``GET /v1/rate`` (no wallet required)."""

        return dict(
            self._request(
                "GET", "/v1/rate", telegram_user_id=telegram_user_id
            )
            or {}
        )

    def list_payees(
        self, payer: str, *, telegram_user_id: int | None = None
    ) -> Any:
        return self._request(
            "GET",
            "/v1/payees",
            payer=payer,
            telegram_user_id=telegram_user_id,
            params={"payer": payer},
        )

    def create_payee(
        self,
        payer: str,
        name: str,
        wallet: str,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        return dict(
            self._request(
                "POST",
                "/v1/payees",
                payer=payer,
                telegram_user_id=telegram_user_id,
                body={"name": name, "wallet": wallet},
            )
            or {}
        )

    def create_quote(
        self,
        payer: str,
        payee_id: str,
        amount_in_usdc: int,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        return dict(
            self._request(
                "POST",
                "/v1/quotes",
                payer=payer,
                telegram_user_id=telegram_user_id,
                body={"payee_id": payee_id, "amount_in_usdc": int(amount_in_usdc)},
            )
            or {}
        )

    def create_payout(
        self,
        payer: str,
        quote_id: str,
        *,
        auto_submit: bool = False,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        return dict(
            self._request(
                "POST",
                "/v1/payouts",
                payer=payer,
                telegram_user_id=telegram_user_id,
                body={"quote_id": quote_id, "auto_submit": bool(auto_submit)},
            )
            or {}
        )

    def list_payouts(
        self, payer: str, *, telegram_user_id: int | None = None
    ) -> Any:
        return self._request(
            "GET",
            "/v1/payouts",
            payer=payer,
            telegram_user_id=telegram_user_id,
            params={"payer": payer},
        )

    def get_rules(
        self, payer: str, *, telegram_user_id: int | None = None
    ) -> Any:
        return self._request(
            "GET",
            "/v1/rules",
            payer=payer,
            telegram_user_id=telegram_user_id,
            params={"payer": payer},
        )

    def chat(
        self,
        payer: str,
        message: str,
        *,
        conversation_id: str | None = None,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        """``POST /v1/chat`` with the bot service identity.

        The chat endpoint never moves money. ``X-Bot-Token`` authenticates the
        bot, ``X-Telegram-User`` names the chat and ``X-Payer`` is the wallet
        already linked to it (the API re-checks the link on every call).
        """

        body: dict[str, Any] = {"message": str(message)}
        if conversation_id:
            body["conversation_id"] = str(conversation_id)
        return dict(
            self._request(
                "POST",
                "/v1/chat",
                payer=payer,
                telegram_user_id=telegram_user_id,
                body=body,
            )
            or {}
        )

    def vault_status(
        self, *, telegram_user_id: int | None = None
    ) -> Mapping[str, Any]:
        return dict(
            self._request(
                "GET",
                "/v1/vault",
                telegram_user_id=telegram_user_id,
            )
            or {}
        )

    def vault_pay(
        self,
        payer: str,
        payee_id: str,
        amount_in_usdc: int,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        return dict(
            self._request(
                "POST",
                "/v1/vault/pay",
                payer=payer,
                telegram_user_id=telegram_user_id,
                body={
                    "payee_id": payee_id,
                    "amount_usdc": int(amount_in_usdc),
                },
            )
            or {}
        )

    def create_rule(
        self,
        payer: str,
        proposal: Mapping[str, Any],
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        """``POST /v1/rules`` with only the values the user confirmed."""

        return dict(
            self._request(
                "POST",
                "/v1/rules",
                payer=payer,
                telegram_user_id=telegram_user_id,
                body=dict(proposal),
            )
            or {}
        )

    def set_rule_active(
        self,
        payer: str,
        *,
        paused: bool,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        """Pause or resume through the rules API.

        The current contract has no pause/resume route; a 404/405 is reported
        as ``RULES_UNAVAILABLE`` rather than guessed at. Nothing is submitted.
        """

        path = "/v1/rules/pause" if paused else "/v1/rules/resume"
        try:
            return dict(
                self._request(
                    "POST",
                    path,
                    payer=payer,
                    telegram_user_id=telegram_user_id,
                    body={},
                )
                or {}
            )
        except ApiError as exc:
            if exc.status in (404, 405):
                raise ApiError(
                    "RULES_UNAVAILABLE",
                    "the API does not expose a rules pause/resume endpoint",
                    status=exc.status,
                ) from exc
            raise

    def approve_payout(
        self,
        payer: str,
        payout_id: str,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        """POST ``/v1/payouts/{id}/approve``.

        The endpoint is not in the current API contract; a build without it
        answers 404/405 and that is reported as ``APPROVAL_FLOW_DISABLED``
        rather than guessed at. A genuine ``NOT_FOUND`` (payout unknown) is
        passed through untouched.
        """

        try:
            return dict(
                self._request(
                    "POST",
                    f"/v1/payouts/{payout_id}/approve",
                    payer=payer,
                    telegram_user_id=telegram_user_id,
                )
                or {}
            )
        except ApiError as exc:
            if exc.status in (404, 405) and exc.code == "VALIDATION":
                raise ApiError(
                    "APPROVAL_FLOW_DISABLED",
                    "the API does not expose an approve endpoint",
                    status=exc.status,
                ) from exc
            raise

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


class LinkApi(Protocol):
    """The wallet-link endpoints owned by B9 (``backend/INTERFACE.md`` §16)."""

    def create_link_code(self, telegram_user_id: int) -> Mapping[str, Any]:
        ...

    def link_status(
        self, code: str, *, telegram_user_id: int | None = None
    ) -> Mapping[str, Any]:
        ...


class LinkClient:
    """Bot-authenticated client for ``POST /v1/link/code`` + ``GET /v1/link/status``.

    The shared secret travels in ``X-Bot-Token`` and never appears in a message
    or in ``repr``. Without it the bot refuses to mint codes rather than falling
    back to an unauthenticated call.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8790",
        internal_token: str = "",
        *,
        timeout: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = internal_token
        self._client = http_client or httpx.Client(timeout=timeout)
        self._owns_client = http_client is None

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"LinkClient(base_url={self.base_url!r}, token={'set' if self._token else 'unset'})"

    def _request(
        self,
        method: str,
        path: str,
        *,
        telegram_user_id: int | None = None,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Any:
        if not self._token:
            raise ApiError(
                "NOT_CONFIGURED",
                "NR_BOT_INTERNAL_TOKEN is not set, so the bot cannot mint link codes",
            )
        headers = {"X-Bot-Token": self._token}
        if telegram_user_id is not None:
            headers["X-Telegram-User"] = str(int(telegram_user_id))
        url = f"{self.base_url}{path}"
        try:
            response = self._client.request(
                method,
                url,
                params=dict(params or {}),
                json=dict(body) if body is not None else None,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise ApiError(
                "CHAIN_UNAVAILABLE", f"link service is unreachable: {exc}"
            ) from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                "CHAIN_UNAVAILABLE",
                f"link service returned non-JSON (HTTP {response.status_code})",
                status=response.status_code,
            ) from exc

        if isinstance(payload, Mapping) and payload.get("ok") is False:
            raise ApiError(
                str(payload.get("code") or "VALIDATION"),
                str(payload.get("message") or "link request failed"),
                status=response.status_code,
            )
        if response.status_code >= 400:
            code = (
                "NOT_CONFIGURED"
                if response.status_code in (401, 403)
                else "CHAIN_UNAVAILABLE"
            )
            raise ApiError(
                code,
                f"link service returned HTTP {response.status_code}",
                status=response.status_code,
            )
        return payload

    def create_link_code(self, telegram_user_id: int) -> Mapping[str, Any]:
        return dict(
            self._request(
                "POST",
                "/v1/link/code",
                telegram_user_id=telegram_user_id,
                body={"telegram_user_id": int(telegram_user_id)},
            )
            or {}
        )

    def link_status(
        self, code: str, *, telegram_user_id: int | None = None
    ) -> Mapping[str, Any]:
        return dict(
            self._request(
                "GET",
                "/v1/link/status",
                telegram_user_id=telegram_user_id,
                params={"code": str(code)},
            )
            or {}
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


# ---------------------------------------------------------------------- cache
@dataclass
class QuoteRef:
    quote_id: str
    user_id: int
    chat_id: int
    message_id: int
    payee_id: str
    payee_name: str
    payee_wallet: str
    amount_in_usdc: int
    expires_at: int
    amount_out_cngn: int = 0


@dataclass
class PaydaySession:
    token: str
    user_id: int
    chat_id: int
    message_id: int
    quotes: list[QuoteRef]
    expires_at: int


@dataclass
class AutoPayRef:
    """One explicit vault payout awaiting the user's confirm tap."""

    token: str
    user_id: int
    chat_id: int
    message_id: int
    payee_id: str
    payee_name: str
    payee_wallet: str
    amount_in_usdc: int
    expires_at: int


@dataclass
class PendingSign:
    """One built payout the bot is waiting to see settle on-chain."""

    payout_id: str
    user_id: int
    chat_id: int
    payee_name: str
    amount_in_usdc: int
    amount_out_cngn: int
    created_at: float


@dataclass
class ConnectRef:
    """One link code the bot minted, so a callback can re-check it."""

    code: str
    user_id: int
    chat_id: int
    message_id: int
    url: str
    expires_at: int


@dataclass
class AgentActionRef:
    """One proposed chat action waiting for the user to confirm it."""

    token: str
    user_id: int
    chat_id: int
    message_id: int
    kind: str  # ``rules`` | ``quote`` | ``pause``
    payload: dict[str, Any]


class _PayeeResolutionError(Exception):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


class _AgentProposalError(Exception):
    """A chat proposal that cannot become a rules body without inventing data."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_list(payload: Any, *keys: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [dict(item) for item in payload if isinstance(item, Mapping)]
    if isinstance(payload, Mapping):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return [dict(item) for item in value if isinstance(item, Mapping)]
        if payload.get("id"):
            return [dict(payload)]
    return []


def parse_usdc_amount(raw: str) -> int | None:
    """Parse a human USDC amount into base units exactly (no floats).

    ``5`` -> ``5_000_000``; ``5.25`` -> ``5_250_000``; ``$5`` and ``5usdc`` are
    accepted. More than six decimals is rejected rather than rounded.
    """

    text = str(raw or "").strip().lower().replace(",", "").replace("$", "")
    if text.endswith("usdc"):
        text = text[:-4].strip()
    if not text:
        return None
    match = re.fullmatch(r"(\d+)(?:\.(\d{1,6}))?", text)
    if not match:
        return None
    whole = int(match.group(1))
    frac = (match.group(2) or "").ljust(6, "0")
    amount = whole * 1_000_000 + int(frac)
    return amount if amount > 0 else None


def _proposal_amount(value: Any) -> int | None:
    """Parse a proposed USDC amount. Missing/zero is ``None``, never defaulted."""

    if value is None or value == "" or value is False:
        return None
    try:
        if isinstance(value, (int, float)) and int(value) == 0:
            return None
    except (TypeError, ValueError):
        return None
    return parse_usdc_amount(str(value))


class TelegramApp:
    """Routes one Telegram update to a command or a callback."""

    def __init__(
        self,
        bot: BotClient,
        store: TelegramStore,
        api: ApiClient,
        config: TelegramConfig,
        *,
        clock: Any | None = None,
        link_api: LinkApi | None = None,
    ) -> None:
        self.bot = bot
        self.store = store
        self.api = api
        self.config = config
        self._clock = clock or _epoch_now
        if link_api is not None:
            self.link_api: LinkApi = link_api
        elif callable(getattr(api, "create_link_code", None)):
            self.link_api = api  # a fake or a combined client
        else:
            self.link_api = LinkClient(
                config.link_api_url,
                config.bot_internal_token,
                timeout=config.api_timeout,
            )
        self.quotes: dict[str, QuoteRef] = {}
        self.paydays: dict[str, PaydaySession] = {}
        self.pending_signs: dict[str, PendingSign] = {}
        self.autopays: dict[str, AutoPayRef] = {}
        self._pending_lock = threading.Lock()
        self.connects: dict[str, ConnectRef] = {}
        self.agent_actions: dict[str, AgentActionRef] = {}
        self.conversations: dict[int, str] = {}
        self._commands: dict[str, Any] = {
            "/start": self._cmd_start,
            "/help": self._cmd_help,
            "/connect": self._cmd_connect,
            "/unlink": self._cmd_unlink,
            "/menu": self._cmd_menu,
            "/settings": self._cmd_settings,
            "/agent": self._cmd_agent,
            "/rate": self._cmd_rate,
            "/pay": self._cmd_pay,
            "/payday": self._cmd_payday,
            "/vault": self._cmd_vault,
            "/auto": self._cmd_auto,
            "/cancel": self._cmd_cancel,
            "/approve": self._cmd_approve,
            "/status": self._cmd_status,
            "/receipt": self._cmd_receipt,
            "/receipts": self._cmd_receipts,
            "/rules": self._cmd_rules,
            "/pause": self._cmd_pause,
            "/resume": self._cmd_resume,
            "/revoke": self._cmd_revoke,
        }

    # ------------------------------------------------------------------ entry
    def handle_update(self, update: Mapping[str, Any]) -> bool:
        message = update.get("message")
        if isinstance(message, Mapping):
            return self.handle_message(message)
        callback = update.get("callback_query")
        if isinstance(callback, Mapping):
            return self.handle_callback(callback)
        return False

    def handle_message(self, message: Mapping[str, Any]) -> bool:
        text = str(message.get("text") or "").strip()
        chat_id = _chat_id(message)
        user_id = _user_id(message)
        if chat_id is None or user_id is None:
            return False
        if not text:
            return False
        if not text.startswith("/"):
            # Free text is the conversational agent, not an unknown command.
            self._cmd_agent(chat_id, user_id, text)
            return True
        head, _, args = text.partition(" ")
        command = head.split("@", 1)[0].lower()
        handler = self._commands.get(command)
        if handler is None:
            self._say(chat_id, f"Unknown command {command[:32]}. Try /help.")
            return True
        handler(chat_id, user_id, args.strip())
        return True

    def handle_callback(self, callback: Mapping[str, Any]) -> bool:
        callback_id = str(callback.get("id") or "")
        user_id = _user_id(callback)
        message = _as_mapping(callback.get("message"))
        chat_id = _chat_id(message)
        message_id = int(message.get("message_id") or 0)
        data = str(callback.get("data") or "")
        action, _, argument = data.partition(":")

        if user_id is None or chat_id is None or message_id == 0:
            self._answer(callback_id, "This action is not available here.", alert=True)
            return False

        # Link, menu and settings work before a wallet exists; everything else
        # needs one, because every other callback can lead to money.
        if action == "connect":
            self._callback_connect(callback_id, chat_id, user_id, message_id, argument)
            return True
        if action == "menu":
            self._callback_menu(callback_id, chat_id, user_id, message_id, argument)
            return True
        if action == "settings":
            self._callback_settings(
                callback_id, chat_id, user_id, message_id, argument
            )
            return True

        if self.store.get(user_id) is None:
            self._answer(
                callback_id, "Link a wallet first with /connect.", alert=True
            )
            return True

        if action == "agent":
            self._callback_agent(
                callback_id, chat_id, user_id, message_id, argument
            )
            return True
        if action == "pay":
            self._callback_pay(callback_id, chat_id, user_id, message_id, argument)
            return True
        if action == "refresh":
            self._callback_refresh(
                callback_id, chat_id, user_id, message_id, argument
            )
            return True
        if action == "cancel":
            self._callback_cancel(callback_id, chat_id, user_id, message_id, argument)
            return True
        if action == "approve":
            self._callback_approve(
                callback_id, chat_id, user_id, message_id, argument
            )
            return True
        if action == "payday":
            self._callback_payday(callback_id, chat_id, user_id, message_id, argument)
            return True
        if action == "payday_cancel":
            self._callback_payday_cancel(
                callback_id, chat_id, user_id, message_id, argument
            )
            return True
        if action == "autopay":
            self._callback_autopay(
                callback_id, chat_id, user_id, message_id, argument
            )
            return True
        if action == "autopay_cancel":
            self._callback_autopay_cancel(
                callback_id, chat_id, user_id, message_id, argument
            )
            return True

        self._answer(callback_id, "Unknown action.")
        return True

    # --------------------------------------------------------------- commands
    def _cmd_start(self, chat_id: int, user_id: int, args: str) -> None:
        linked = self.store.get(user_id)
        self._say(chat_id, fmt.welcome_text(linked=linked))

    def _cmd_help(self, chat_id: int, user_id: int, args: str) -> None:
        self._say(chat_id, fmt.help_text())

    # ------------------------------------------------------------------ agent
    def _cmd_agent(self, chat_id: int, user_id: int, args: str) -> None:
        """Free text and ``/agent`` both call the same ``POST /v1/chat``."""

        wallet = self.store.get(user_id)
        if wallet is None:
            self._say(
                chat_id,
                fmt.agent_needs_link_text(),
                fmt.connect_required_keyboard(),
            )
            return
        message = args.strip()
        if not message:
            self._say(chat_id, fmt.agent_usage_text())
            return
        self._ask_agent(chat_id, user_id, wallet, message)

    def _ask_agent(
        self, chat_id: int, user_id: int, wallet: str, message: str
    ) -> None:
        chat = getattr(self.api, "chat", None)
        if not callable(chat):
            self._say(chat_id, fmt.agent_unavailable_text("NOT_CONFIGURED"))
            return
        try:
            response = chat(
                wallet,
                message,
                conversation_id=self.conversations.get(user_id),
                telegram_user_id=user_id,
            )
        except ApiError as exc:
            self._say(chat_id, fmt.agent_unavailable_text(exc.code, exc.message))
            return

        conversation_id = str(response.get("conversation_id") or "").strip()
        if conversation_id:
            self.conversations[user_id] = conversation_id

        reply = str(response.get("reply") or "").strip()
        action = response.get("action")
        if not isinstance(action, Mapping):
            self._say(chat_id, fmt.agent_reply_text(reply))
            return

        kind = str(action.get("type") or "").strip().lower()
        if kind in {"quote", "pay"}:
            self._agent_propose_quote(chat_id, user_id, wallet, reply, action)
            return
        if kind == "set_rules":
            self._agent_propose_rules(chat_id, user_id, reply, action)
            return
        if kind in {"pause", "resume"}:
            self._agent_propose_pause(
                chat_id, user_id, reply, paused=(kind == "pause")
            )
            return

        # An action type this build does not render is shown as plain chat; it
        # is never guessed into a money action.
        self._say(chat_id, fmt.agent_reply_text(reply))

    def _agent_propose_quote(
        self,
        chat_id: int,
        user_id: int,
        wallet: str,
        reply: str,
        action: Mapping[str, Any],
    ) -> None:
        payee_id = str(action.get("payee_id") or "").strip()
        amount = parse_usdc_amount(str(action.get("amount_usdc") or ""))
        if not payee_id or amount is None:
            self._say(chat_id, fmt.agent_bad_action_text())
            return
        payee_name = (
            self._payee_name(wallet, payee_id, user_id)
            or fmt.short_wallet(payee_id)
        )
        token = secrets.token_hex(8)
        self._prune_agent_actions()
        ref = AgentActionRef(
            token=token,
            user_id=user_id,
            chat_id=chat_id,
            message_id=0,
            kind="quote",
            payload={
                "payee_id": payee_id,
                "amount_in_usdc": amount,
                "payee_name": payee_name,
            },
        )
        self.agent_actions[token] = ref
        sent = self._say(
            chat_id,
            fmt.agent_quote_proposal_text(
                reply,
                payee_name=payee_name,
                amount_in_usdc=amount,
            ),
            fmt.agent_quote_keyboard(token),
        )
        ref.message_id = int((sent or {}).get("message_id") or 0)

    def _agent_propose_rules(
        self,
        chat_id: int,
        user_id: int,
        reply: str,
        action: Mapping[str, Any],
    ) -> None:
        try:
            proposal = self._agent_rules_body(action)
        except _AgentProposalError as exc:
            self._say(chat_id, exc.text)
            return
        token = secrets.token_hex(8)
        self._prune_agent_actions()
        ref = AgentActionRef(
            token=token,
            user_id=user_id,
            chat_id=chat_id,
            message_id=0,
            kind="rules",
            payload=proposal,
        )
        self.agent_actions[token] = ref
        sent = self._say(
            chat_id,
            fmt.agent_rules_proposal_text(reply, proposal),
            fmt.agent_rules_keyboard(token),
        )
        ref.message_id = int((sent or {}).get("message_id") or 0)

    def _agent_rules_body(self, action: Mapping[str, Any]) -> dict[str, Any]:
        """Build a rules body from the proposal only. No caps are invented."""

        per = _proposal_amount(action.get("per_payout_cap_usdc"))
        weekly = _proposal_amount(action.get("weekly_cap_usdc"))
        if per is None or weekly is None:
            raise _AgentProposalError(fmt.agent_rules_incomplete_text())
        if per > weekly:
            raise _AgentProposalError(fmt.agent_rules_order_text())

        try:
            min_rate = int(action.get("min_rate_micro") or 0)
        except (TypeError, ValueError) as exc:
            raise _AgentProposalError(fmt.agent_bad_action_text()) from exc
        if min_rate < 0:
            raise _AgentProposalError(fmt.agent_bad_action_text())
        approval_raw = action.get("approval_threshold_usdc")
        if approval_raw in (None, "", 0, "0"):
            approval = 0
        else:
            approval = _proposal_amount(approval_raw)
            if approval is None:
                raise _AgentProposalError(fmt.agent_bad_action_text())

        body: dict[str, Any] = {
            "per_payout_cap_usdc": per,
            "weekly_cap_usdc": weekly,
            "min_rate_micro": min_rate,
            "approval_threshold_usdc": approval,
            "payee_allowlist": [],
        }
        expires = action.get("expires_at")
        if expires not in (None, ""):
            epoch = fmt.parse_epoch(expires)
            if epoch is None:
                raise _AgentProposalError(fmt.agent_bad_action_text())
            body["expires_at"] = epoch
        return body

    def _agent_propose_pause(
        self,
        chat_id: int,
        user_id: int,
        reply: str,
        *,
        paused: bool,
    ) -> None:
        token = secrets.token_hex(8)
        self._prune_agent_actions()
        ref = AgentActionRef(
            token=token,
            user_id=user_id,
            chat_id=chat_id,
            message_id=0,
            kind="pause",
            payload={"paused": bool(paused)},
        )
        self.agent_actions[token] = ref
        sent = self._say(
            chat_id,
            fmt.agent_pause_proposal_text(reply, paused=paused),
            fmt.agent_pause_keyboard(token, paused=paused),
        )
        ref.message_id = int((sent or {}).get("message_id") or 0)

    def _prune_agent_actions(self) -> None:
        limit = 200
        if len(self.agent_actions) <= limit:
            return
        for token in list(self.agent_actions)[: len(self.agent_actions) - limit]:
            self.agent_actions.pop(token, None)


    # ---------------------------------------------------------------- connect
    def _cmd_connect(self, chat_id: int, user_id: int, args: str) -> None:
        force = args.strip().lower() == "relink"
        wallet = self.store.get(user_id)
        if wallet and not force:
            self._say(
                chat_id,
                fmt.connect_already_linked_text(wallet),
                fmt.menu_keyboard(),
            )
            return
        self._request_connect_code(
            chat_id,
            user_id,
            replace=force,
            already_linked=wallet if force else None,
        )

    def _request_connect_code(
        self,
        chat_id: int,
        user_id: int,
        *,
        replace: bool = False,
        already_linked: str | None = None,
        message_id: int = 0,
    ) -> ConnectRef | None:
        """Mint (or re-show) one link code and render it with two buttons."""

        now = self._now()
        self._prune_connects(now)
        if not replace:
            existing = self._live_connect(user_id, now)
            if existing is not None and existing.chat_id == chat_id:
                self._send_connect(
                    chat_id, existing, message_id=message_id, already_linked=None
                )
                return existing

        try:
            payload = self.link_api.create_link_code(user_id)
        except ApiError as exc:
            text = fmt.connect_unavailable_text(exc.code)
            self._edit_or_send(chat_id, message_id, text, fmt.no_keyboard())
            return None

        code = str(payload.get("code") or "").strip()
        if not code:
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.connect_unavailable_text("CHAIN_UNAVAILABLE"),
                fmt.no_keyboard(),
            )
            return None
        url = str(payload.get("url") or "").strip() or self.config.link_url(code)
        if not url.startswith(("http://", "https://")):
            url = f"{self.config.receipt_base}/{url.lstrip('/')}"
        expires_at = fmt.parse_epoch(payload.get("expires_at")) or (
            now + self.config.connect_ttl_seconds
        )
        self._forget_connects(user_id)
        ref = ConnectRef(
            code=code,
            user_id=user_id,
            chat_id=chat_id,
            message_id=message_id,
            url=url,
            expires_at=expires_at,
        )
        self.connects[code] = ref
        self._send_connect(
            chat_id, ref, message_id=message_id, already_linked=already_linked
        )
        return ref

    def _send_connect(
        self,
        chat_id: int,
        ref: ConnectRef,
        *,
        message_id: int,
        already_linked: str | None,
    ) -> None:
        remaining = max(0, ref.expires_at - self._now())
        text = fmt.connect_intro_text(
            url=ref.url,
            code=ref.code,
            expires_in=remaining,
            already_linked=already_linked,
        )
        keyboard = fmt.connect_keyboard(ref.url, ref.code)
        if message_id:
            self._edit_or_send(chat_id, message_id, text, keyboard)
            return
        sent = self._say(chat_id, text, keyboard)
        ref.message_id = int((sent or {}).get("message_id") or 0)

    def _live_connect(self, user_id: int, now: int) -> ConnectRef | None:
        for ref in self.connects.values():
            if ref.user_id == user_id and ref.expires_at > now:
                return ref
        return None

    def _forget_connects(self, user_id: int) -> None:
        for code in [c for c, ref in self.connects.items() if ref.user_id == user_id]:
            self.connects.pop(code, None)

    def _prune_connects(self, now: int) -> None:
        for code in [
            c for c, ref in self.connects.items() if ref.expires_at + 3600 < now
        ]:
            self.connects.pop(code, None)

    # ------------------------------------------------------------------- menu
    def _cmd_menu(self, chat_id: int, user_id: int, args: str) -> None:
        self._say(
            chat_id,
            fmt.menu_text(linked=self.store.get(user_id)),
            fmt.menu_keyboard(),
        )

    # --------------------------------------------------------------- settings
    def _cmd_settings(self, chat_id: int, user_id: int, args: str) -> None:
        text, keyboard = self._settings_view(user_id)
        self._say(chat_id, text, keyboard)

    def _settings_view(self, user_id: int) -> tuple[str, dict[str, Any]]:
        wallet = self.store.get(user_id)
        rule, _ = self._active_rule(wallet, user_id) if wallet else (None, None)
        notifications = self.store.notifications_enabled(user_id)
        text = fmt.settings_text(
            wallet=wallet,
            rate_source=self._rate_source_label(),
            per_payout_cap_usdc=(
                int(rule.get("per_payout_cap_usdc") or 0) if rule else None
            ),
            weekly_cap_usdc=(
                int(rule.get("weekly_cap_usdc") or 0) if rule else None
            ),
            notifications=notifications,
            language=self.store.language(user_id),
            dev_mode=self.config.dev_mode,
        )
        keyboard = fmt.settings_keyboard(
            notifications=notifications, linked=wallet is not None
        )
        return text, keyboard

    def _rate_source_label(self) -> str:
        if self.config.rate_source == "desk":
            return "GET /v1/rate (live source)"
        return self.config.rate_source

    # ---------------------------------------------------------------- receipts
    def _cmd_receipts(self, chat_id: int, user_id: int, args: str) -> None:
        wallet = self._linked(chat_id, user_id)
        if wallet is None:
            return
        try:
            payouts = _as_list(
                self.api.list_payouts(wallet, telegram_user_id=user_id),
                "payouts",
                "items",
            )
        except ApiError as exc:
            self._say(chat_id, fmt.api_unavailable_text("Receipts", exc.code))
            return
        with_receipt = [p for p in payouts if p.get("receipt_id")]
        if not with_receipt:
            self._say(chat_id, fmt.no_receipts_text())
            return
        with_receipt.sort(
            key=lambda p: fmt.parse_epoch(p.get("created_at")) or 0, reverse=True
        )
        names = self._payee_names(wallet, user_id)
        rows = [
            {
                "url": self.config.receipt_url(str(payout["receipt_id"])),
                "amount_out_cngn": int(payout.get("amount_out_cngn") or 0),
                "payee_name": names.get(str(payout.get("payee_id")), ""),
                "created_at": payout.get("created_at"),
            }
            for payout in with_receipt[: self.config.receipts_limit]
        ]
        self._say(chat_id, fmt.receipts_list_text(rows))

    def _payee_names(self, wallet: str, user_id: int) -> dict[str, str]:
        try:
            payees = self._payees(wallet, user_id)
        except ApiError:
            return {}
        return {
            str(payee.get("id")): str(payee.get("name") or "") for payee in payees
        }

    # ----------------------------------------------------------------- cancel
    def _cmd_cancel(self, chat_id: int, user_id: int, args: str) -> None:
        count = 0
        for quote_id in [
            key for key, ref in self.quotes.items() if ref.user_id == user_id
        ]:
            self.quotes.pop(quote_id, None)
            count += 1
        for token in [
            t for t, session in self.paydays.items() if session.user_id == user_id
        ]:
            self.paydays.pop(token, None)
        if count == 0:
            self._say(chat_id, fmt.cancel_nothing_text())
            return
        self._say(chat_id, fmt.cancel_done_text(count))

    # ---------------------------------------------------------------- approve
    def _cmd_approve(self, chat_id: int, user_id: int, args: str) -> None:
        wallet = self._linked(chat_id, user_id)
        if wallet is None:
            return
        parts = args.split()
        payout_id = parts[0] if parts else ""
        if not payout_id:
            self._say(chat_id, fmt.approve_usage_text())
            return
        self._approve_payout(chat_id, wallet, payout_id, user_id)

    def _approve_payout(
        self, chat_id: int, wallet: str, payout_id: str, user_id: int
    ) -> None:
        approve = getattr(self.api, "approve_payout", None)
        if approve is None or not self.config.approvals_enabled:
            self._say(chat_id, fmt.approve_not_enabled_text(payout_id))
            return
        try:
            result = approve(
                wallet, payout_id, telegram_user_id=user_id
            )
        except ApiError as exc:
            if exc.code in {"APPROVAL_FLOW_DISABLED", "NOT_CONFIGURED"}:
                self._say(chat_id, fmt.approve_not_enabled_text(payout_id))
                return
            self._say(chat_id, fmt.failure_text(exc.code, exc.message))
            return
        payload = _as_mapping(result)
        payout = _as_mapping(payload.get("payout")) or payload
        receipt = _as_mapping(payload.get("receipt"))
        receipt_id = str(receipt.get("id") or payout.get("receipt_id") or "")
        status = str(payout.get("status") or "")
        if not payout:
            self._say(chat_id, fmt.failure_text("CHAIN_UNAVAILABLE"))
            return
        if status == "settled" or receipt_id:
            url = self.config.receipt_url(receipt_id) if receipt_id else None
            self._say(chat_id, fmt.paid_text(payout, receipt_url=url))
            return
        if status == "held":
            self._say(chat_id, fmt.held_text(payout))
            return
        if status == "unknown":
            self._say(chat_id, fmt.failure_text("UNKNOWN_OUTCOME"))
            return
        self._say(chat_id, fmt.approve_wrong_state_text(payout))

    def _cmd_unlink(self, chat_id: int, user_id: int, args: str) -> None:
        if self.store.get(user_id) is None:
            self._say(chat_id, fmt.unlinked_text(), fmt.connect_required_keyboard())
            return
        self.store.unlink(user_id)
        self._forget_user(user_id)
        self._say(chat_id, fmt.revoked_text())

    def _cmd_rate(self, chat_id: int, user_id: int, args: str) -> None:
        # One public source for everyone: GET /v1/rate. It carries the live
        # source rate, its timestamp and the stale flag, so a linked wallet is
        # not needed and the fixed config fallback is never dressed up as live.
        try:
            state = self.api.rate(telegram_user_id=user_id)
            nested = _as_mapping(state.get("rate"))
            if nested:
                state = nested
            if not int(state.get("rate_micro") or 0):
                raise ApiError(
                    "RATE_UNAVAILABLE", "/v1/rate returned no rate"
                )
        except ApiError as exc:
            self._say(chat_id, fmt.rate_unavailable_text(exc.code))
            return
        self._say(
            chat_id,
            fmt.rate_text(
                state,
                source=str(state.get("source") or "") or None,
                now=self._now(),
                stale_seconds=self.config.rate_stale_seconds,
            ),
        )

    def _cmd_pay(self, chat_id: int, user_id: int, args: str) -> None:
        wallet = self._linked(chat_id, user_id)
        if wallet is None:
            return
        if self.store.paused(user_id):
            self._say(chat_id, fmt.paused_text())
            return

        parts = args.split(maxsplit=1)
        if not parts:
            self._say(chat_id, fmt.pay_usage_text())
            return
        amount = parse_usdc_amount(parts[0])
        if amount is None:
            self._say(chat_id, fmt.invalid_amount_text(parts[0]))
            return
        target = parts[1].strip() if len(parts) > 1 else ""

        try:
            payees = self._payees(wallet, user_id)
            payee = self._resolve_payee(wallet, payees, target, user_id)
        except ApiError as exc:
            self._say(chat_id, fmt.api_unavailable_text("Payees", exc.code))
            return
        except _PayeeResolutionError as exc:
            self._say(chat_id, exc.text)
            return

        self._quote_for(chat_id, user_id, wallet, payee, amount)

    def _cmd_payday(self, chat_id: int, user_id: int, args: str) -> None:
        wallet = self._linked(chat_id, user_id)
        if wallet is None:
            return
        if self.store.paused(user_id):
            self._say(chat_id, fmt.paused_text())
            return

        try:
            payees = self._payees(wallet, user_id)
            payouts = _as_list(
                self.api.list_payouts(wallet, telegram_user_id=user_id),
                "payouts",
                "items",
            )
        except ApiError as exc:
            self._say(chat_id, fmt.api_unavailable_text("Payday", exc.code))
            return

        last_amounts = _last_amount_by_payee(payouts)
        chosen = [
            (payee, int(last_amounts[str(payee.get("id"))]))
            for payee in payees
            if str(payee.get("id")) in last_amounts
        ]
        if not chosen:
            self._say(chat_id, fmt.payday_empty_text())
            return
        if len(chosen) > MAX_PAYDAY_PAYEES:
            self._say(chat_id, fmt.too_many_payday_text(MAX_PAYDAY_PAYEES))
            return

        refs: list[QuoteRef] = []
        for payee, amount in chosen:
            try:
                quote = self.api.create_quote(
                    wallet, str(payee["id"]), amount, telegram_user_id=user_id
                )
            except ApiError as exc:
                if exc.code == "RULES_REQUIRED":
                    self._rules_required(chat_id)
                    return
                name = str(payee.get("name") or "payee")
                self._say(
                    chat_id,
                    f"Could not quote {name}.\n"
                    f"{fmt.failure_text(exc.code, exc.message)}",
                )
                return
            quote_id = str(quote.get("id") or "")
            if not quote_id:
                self._say(chat_id, fmt.failure_text("CHAIN_UNAVAILABLE"))
                return
            expires_at = fmt.parse_epoch(quote.get("expires_at")) or (
                self._now() + self.config.quote_ttl_seconds
            )
            refs.append(
                QuoteRef(
                    quote_id=quote_id,
                    user_id=user_id,
                    chat_id=chat_id,
                    message_id=0,
                    payee_id=str(payee.get("id") or ""),
                    payee_name=str(payee.get("name") or ""),
                    payee_wallet=str(payee.get("wallet") or ""),
                    amount_in_usdc=int(quote.get("amount_in_usdc") or amount),
                    expires_at=expires_at,
                    amount_out_cngn=int(quote.get("amount_out_cngn") or 0),
                )
            )

        token = secrets.token_hex(8)
        expires_at = min(ref.expires_at for ref in refs)
        rows = [
            {
                "payee_name": ref.payee_name,
                "amount_in_usdc": ref.amount_in_usdc,
                "amount_out_cngn": ref.amount_out_cngn,
            }
            for ref in refs
        ]
        total_in = sum(ref.amount_in_usdc for ref in refs)
        total_out = sum(int(row["amount_out_cngn"]) for row in rows)
        text = fmt.payday_card(
            rows,
            total_in_usdc=total_in,
            total_out_cngn=total_out,
            token=token,
            expires_at=expires_at,
            now=self._now(),
        )
        sent = self._say(chat_id, text, fmt.payday_keyboard(token, len(refs)))
        message_id = int((sent or {}).get("message_id") or 0)
        for ref in refs:
            ref.message_id = message_id
            self.quotes[ref.quote_id] = ref
        self.paydays[token] = PaydaySession(
            token=token,
            user_id=user_id,
            chat_id=chat_id,
            message_id=message_id,
            quotes=refs,
            expires_at=expires_at,
        )

    # ------------------------------------------------------------------- vault
    def _cmd_vault(self, chat_id: int, user_id: int, args: str) -> None:
        wallet = self._linked(chat_id, user_id)
        if wallet is None:
            return
        try:
            status = self.api.vault_status(telegram_user_id=user_id)
        except ApiError as exc:
            self._say(chat_id, fmt.api_unavailable_text("Vault", exc.code))
            return
        self._say(chat_id, fmt.vault_status_text(status))

    def _cmd_auto(self, chat_id: int, user_id: int, args: str) -> None:
        wallet = self._linked(chat_id, user_id)
        if wallet is None:
            return
        if self.store.paused(user_id):
            self._say(chat_id, fmt.paused_text())
            return

        parts = args.split(maxsplit=1)
        if not parts:
            self._say(chat_id, fmt.autopay_usage_text())
            return
        amount = parse_usdc_amount(parts[0])
        if amount is None:
            self._say(chat_id, fmt.invalid_amount_text(parts[0]))
            return
        target = parts[1].strip() if len(parts) > 1 else ""

        try:
            payees = self._payees(wallet, user_id)
        except ApiError as exc:
            self._say(chat_id, fmt.api_unavailable_text("Vault", exc.code))
            return
        try:
            payee = self._resolve_payee(wallet, payees, target, user_id)
        except _PayeeResolutionError as exc:
            self._say(chat_id, exc.text)
            return

        token = secrets.token_hex(8)
        expires_at = self._now() + 300
        sent = self._say(
            chat_id,
            fmt.autopay_card(
                str(payee.get("name") or "payee"),
                amount,
                token=token,
                expires_at=expires_at,
                now=self._now(),
            ),
            fmt.autopay_keyboard(token),
        )
        message_id = int((sent or {}).get("message_id") or 0)
        self.autopays[token] = AutoPayRef(
            token=token,
            user_id=user_id,
            chat_id=chat_id,
            message_id=message_id,
            payee_id=str(payee.get("id") or ""),
            payee_name=str(payee.get("name") or "payee"),
            payee_wallet=str(payee.get("wallet") or ""),
            amount_in_usdc=amount,
            expires_at=expires_at,
        )

    def _cmd_status(self, chat_id: int, user_id: int, args: str) -> None:
        wallet = self._linked(chat_id, user_id)
        if wallet is None:
            return
        try:
            payouts = _as_list(
                self.api.list_payouts(wallet, telegram_user_id=user_id),
                "payouts",
                "items",
            )
        except ApiError as exc:
            self._say(chat_id, fmt.api_unavailable_text("Status", exc.code))
            return
        if not payouts:
            self._say(chat_id, fmt.no_payouts_text())
            return
        payout = _latest(payouts)
        payee_name = self._payee_name(wallet, payout.get("payee_id"), user_id)
        receipt_id = payout.get("receipt_id")
        url = self.config.receipt_url(str(receipt_id)) if receipt_id else None
        self._say(
            chat_id,
            fmt.status_text(payout, payee_name=payee_name, receipt_url=url),
        )

    def _cmd_receipt(self, chat_id: int, user_id: int, args: str) -> None:
        wallet = self._linked(chat_id, user_id)
        if wallet is None:
            return
        try:
            payouts = _as_list(
                self.api.list_payouts(wallet, telegram_user_id=user_id),
                "payouts",
                "items",
            )
        except ApiError as exc:
            self._say(chat_id, fmt.api_unavailable_text("Receipt", exc.code))
            return
        with_receipt = [p for p in payouts if p.get("receipt_id")]
        if not with_receipt:
            self._say(chat_id, fmt.no_receipt_text())
            return
        payout = _latest(with_receipt)
        url = self.config.receipt_url(str(payout["receipt_id"]))
        self._say(chat_id, fmt.receipt_text(url))

    def _cmd_rules(self, chat_id: int, user_id: int, args: str) -> None:
        wallet = self._linked(chat_id, user_id)
        if wallet is None:
            return
        rule, rules_code = self._active_rule(wallet, user_id)
        if rule is not None:
            self._say(chat_id, fmt.rules_text(rule, wallet=wallet))
            return
        if rules_code is not None:
            self._say(chat_id, fmt.api_unavailable_text("Rules", rules_code))
            return
        # No signed rule for this payer: never dress config constants up as
        # their limits. Send them to the consent page instead.
        self._say(
            chat_id,
            fmt.no_rules_text(),
            fmt.rules_keyboard(self.config.rules_url),
        )

    def _active_rule(
        self, wallet: str, user_id: int
    ) -> tuple[Mapping[str, Any] | None, str | None]:
        try:
            payload = self.api.get_rules(wallet, telegram_user_id=user_id)
        except ApiError as exc:
            return None, exc.code
        rules = _as_list(payload, "rules", "items")
        if not rules:
            return None, None
        active = [r for r in rules if r.get("active", True)] or rules
        return max(active, key=lambda item: int(item.get("version") or 0)), None

    def _rules_required(self, chat_id: int) -> None:
        self._say(
            chat_id,
            fmt.rules_required_text(),
            fmt.rules_keyboard(self.config.rules_url),
        )

    def _cmd_pause(self, chat_id: int, user_id: int, args: str) -> None:
        if self._linked(chat_id, user_id) is None:
            return
        self.store.set_state(user_id, "paused", "1")
        self._say(chat_id, fmt.paused_text())

    def _cmd_resume(self, chat_id: int, user_id: int, args: str) -> None:
        if self._linked(chat_id, user_id) is None:
            return
        self.store.set_state(user_id, "paused", "0")
        self._say(chat_id, fmt.resumed_text())

    def _cmd_revoke(self, chat_id: int, user_id: int, args: str) -> None:
        if self.store.get(user_id) is None:
            self._say(chat_id, fmt.unlinked_text())
            return
        self.store.unlink(user_id)
        self._forget_user(user_id)
        self._say(chat_id, fmt.revoked_text())

    # -------------------------------------------------------------- callbacks
    def _callback_connect(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        argument: str,
    ) -> None:
        kind, _, code = argument.partition(":")
        if kind in {"new", ""}:
            self._answer(callback_id, "Making a new code…")
            self._request_connect_code(
                chat_id,
                user_id,
                replace=True,
                already_linked=self.store.get(user_id),
                message_id=message_id,
            )
            return
        if kind != "check":
            self._answer(callback_id, "Unknown action.")
            return

        ref = self.connects.get(code)
        if ref is not None and ref.user_id != user_id:
            self._answer(
                callback_id,
                "This link code is not available in this chat.",
                alert=True,
            )
            return
        if ref is not None and self._now() >= ref.expires_at:
            self.connects.pop(code, None)
            self._answer(callback_id, "This code expired.", alert=True)
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.connect_expired_text(),
                fmt.new_code_keyboard(),
            )
            return

        try:
            status = self.link_api.link_status(
                code, telegram_user_id=user_id
            )
        except ApiError as exc:
            if exc.code in {"NOT_FOUND", "VALIDATION"}:
                self._answer(callback_id, "This code is not recognised.", alert=True)
                self._edit_or_send(
                    chat_id,
                    message_id,
                    fmt.connect_unknown_code_text(),
                    fmt.new_code_keyboard(),
                )
                return
            self._answer(callback_id, f"Check failed: {exc.code}", alert=True)
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.api_unavailable_text("Wallet link", exc.code),
                fmt.no_keyboard(),
            )
            return

        if bool(status.get("expired")) or (
            bool(status.get("used")) and not bool(status.get("linked"))
        ):
            self.connects.pop(code, None)
            self._answer(callback_id, "This code expired.", alert=True)
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.connect_expired_text(),
                fmt.new_code_keyboard(),
            )
            return

        if not bool(status.get("linked")) or status.get("used") is False:
            self._answer(
                callback_id,
                "Not linked yet. Sign the message on the web page first.",
                alert=True,
            )
            return

        owner = status.get("telegram_user_id")
        if owner is not None and str(owner) != str(user_id):
            self._answer(
                callback_id,
                "This link code is not available in this chat.",
                alert=True,
            )
            return

        wallet = str(status.get("wallet") or "").strip()

        # A code this bot did not mint (a restart, or a forwarded message) is
        # only usable when the link service already wrote the wallet for *this*
        # user -- it mirrors into telegram_links. Otherwise a forwarded code
        # would let one chat bind another person's wallet.
        if ref is None:
            existing = self.store.get(user_id)
            if existing is None:
                self._answer(
                    callback_id,
                    "This link code is not available in this chat.",
                    alert=True,
                )
                self._edit_or_send(
                    chat_id,
                    message_id,
                    fmt.connect_bad_code_text(),
                    fmt.new_code_keyboard(),
                )
                return
            self._answer(callback_id, "Wallet linked")
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.connect_linked_text(existing),
                fmt.menu_keyboard(),
            )
            return

        if not BASE58_RE.match(wallet):
            self._answer(
                callback_id, "The link service returned an invalid wallet.", alert=True
            )
            self._edit_or_send(
                chat_id, message_id, fmt.link_invalid_text(wallet), fmt.no_keyboard()
            )
            return

        self.store.link(user_id, wallet)
        self._forget_connects(user_id)
        self._answer(callback_id, "Wallet linked")
        self._edit_or_send(
            chat_id,
            message_id,
            fmt.connect_linked_text(wallet),
            fmt.menu_keyboard(),
        )

    def _callback_menu(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        action: str,
    ) -> None:
        action = action or "home"
        handlers = {
            "pay": lambda: self._cmd_pay(chat_id, user_id, ""),
            "payday": lambda: self._cmd_payday(chat_id, user_id, ""),
            "status": lambda: self._cmd_status(chat_id, user_id, ""),
            "receipts": lambda: self._cmd_receipts(chat_id, user_id, ""),
            "rules": lambda: self._cmd_rules(chat_id, user_id, ""),
            "settings": lambda: self._cmd_settings(chat_id, user_id, ""),
            "help": lambda: self._cmd_help(chat_id, user_id, ""),
            "agent": lambda: self._cmd_agent(chat_id, user_id, ""),
            "connect": lambda: self._cmd_connect(chat_id, user_id, ""),
        }
        if action == "home":
            self._answer(callback_id)
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.menu_text(linked=self.store.get(user_id)),
                fmt.menu_keyboard(),
            )
            return
        handler = handlers.get(action)
        if handler is None:
            self._answer(callback_id, "Unknown action.")
            return
        self._answer(callback_id)
        handler()

    def _callback_settings(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        action: str,
    ) -> None:
        if action == "notify":
            enabled = self.store.toggle_notifications(user_id)
            self._answer(
                callback_id, f"Notifications {'on' if enabled else 'off'}."
            )
        elif action == "lang":
            self.store.set_language(user_id, "en")
            self._answer(
                callback_id, "Only English ships in this build.", alert=True
            )
        else:
            self._answer(callback_id, "Unknown action.")
            return
        text, keyboard = self._settings_view(user_id)
        self._edit_or_send(chat_id, message_id, text, keyboard)

    def _callback_approve(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        payout_id: str,
    ) -> None:
        wallet = self.store.get(user_id)
        if wallet is None:
            self._answer(callback_id, "Link a wallet first with /connect.", alert=True)
            return
        if not payout_id:
            self._answer(callback_id, fmt.approve_usage_text(), alert=True)
            return
        self._answer(callback_id, "Approving…")
        self._approve_payout(chat_id, wallet, payout_id, user_id)

    # ---------------------------------------------------------------- agent CB
    def _callback_agent(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        argument: str,
    ) -> None:
        kind, _, token = argument.partition(":")
        ref = self.agent_actions.get(token)
        if ref is None or ref.user_id != user_id or ref.chat_id != chat_id:
            self._answer(
                callback_id,
                "This proposal is no longer available. Ask the assistant again.",
                alert=True,
            )
            return
        if kind == "cancel":
            self.agent_actions.pop(token, None)
            self._answer(callback_id, "Cancelled")
            self._edit_or_send(
                chat_id, message_id, fmt.agent_cancelled_text(), fmt.no_keyboard()
            )
            return

        wallet = self.store.get(user_id)
        if wallet is None:
            self.agent_actions.pop(token, None)
            self._answer(callback_id, "Link a wallet first with /connect.", alert=True)
            self._edit_or_send(
                chat_id, message_id, fmt.unlinked_text(), fmt.connect_required_keyboard()
            )
            return

        if ref.kind == "quote" and kind == "quote":
            self._confirm_agent_quote(
                callback_id, chat_id, user_id, message_id, wallet, ref
            )
            return
        if ref.kind == "rules" and kind == "rules":
            self._confirm_agent_rules(
                callback_id, chat_id, user_id, message_id, wallet, ref
            )
            return
        if ref.kind == "pause" and kind == "pause":
            self._confirm_agent_pause(
                callback_id, chat_id, user_id, message_id, wallet, ref
            )
            return
        self._answer(callback_id, "Unknown action.")

    def _confirm_agent_quote(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        wallet: str,
        ref: AgentActionRef,
    ) -> None:
        self.agent_actions.pop(ref.token, None)
        if self.store.paused(user_id):
            self._answer(callback_id, "Payments are paused.", alert=True)
            self._edit_or_send(chat_id, message_id, fmt.paused_text(), fmt.no_keyboard())
            return
        self._answer(callback_id, "Quoting…")
        try:
            quote = self.api.create_quote(
                wallet,
                str(ref.payload.get("payee_id") or ""),
                int(ref.payload.get("amount_in_usdc") or 0),
                telegram_user_id=user_id,
            )
        except ApiError as exc:
            if exc.code == "RULES_REQUIRED":
                self._edit_or_send(
                    chat_id,
                    message_id,
                    fmt.rules_required_text(),
                    fmt.rules_keyboard(self.config.rules_url),
                )
                return
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.failure_text(exc.code, exc.message),
                fmt.no_keyboard(),
            )
            return
        quote_id = str(quote.get("id") or "")
        if not quote_id:
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.failure_text("CHAIN_UNAVAILABLE"),
                fmt.no_keyboard(),
            )
            return
        payee_name = str(ref.payload.get("payee_name") or "")
        payee_id = str(ref.payload.get("payee_id") or "")
        expires_at = fmt.parse_epoch(quote.get("expires_at")) or (
            self._now() + self.config.quote_ttl_seconds
        )
        quote_ref = QuoteRef(
            quote_id=quote_id,
            user_id=user_id,
            chat_id=chat_id,
            message_id=message_id,
            payee_id=payee_id,
            payee_name=payee_name,
            payee_wallet="",
            amount_in_usdc=int(quote.get("amount_in_usdc") or 0),
            expires_at=expires_at,
            amount_out_cngn=int(quote.get("amount_out_cngn") or 0),
        )
        self.quotes[quote_id] = quote_ref
        self._prune_quotes()
        self._edit_or_send(
            chat_id,
            message_id,
            fmt.quote_card(
                quote,
                payee_name=payee_name,
                now=self._now(),
                source="POST /v1/quotes",
                stale_seconds=self.config.rate_stale_seconds,
            ),
            fmt.quote_keyboard(quote_id),
        )

    def _confirm_agent_rules(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        wallet: str,
        ref: AgentActionRef,
    ) -> None:
        self.agent_actions.pop(ref.token, None)
        self._answer(callback_id, "Saving rules…")
        create_rule = getattr(self.api, "create_rule", None)
        if not callable(create_rule):
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.agent_rules_failed_text("NOT_CONFIGURED"),
                fmt.no_keyboard(),
            )
            return
        try:
            rule = create_rule(
                wallet, ref.payload, telegram_user_id=user_id
            )
        except ApiError as exc:
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.agent_rules_failed_text(exc.code, exc.message),
                fmt.no_keyboard(),
            )
            return
        if not rule or not rule.get("id"):
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.agent_rules_failed_text("CHAIN_UNAVAILABLE"),
                fmt.no_keyboard(),
            )
            return
        self._edit_or_send(
            chat_id,
            message_id,
            fmt.agent_rules_saved_text(rule, wallet=wallet),
            fmt.no_keyboard(),
        )

    def _confirm_agent_pause(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        wallet: str,
        ref: AgentActionRef,
    ) -> None:
        paused = bool(ref.payload.get("paused"))
        self.agent_actions.pop(ref.token, None)
        self._answer(callback_id, "Pausing…" if paused else "Resuming…")
        set_rule_active = getattr(self.api, "set_rule_active", None)
        if not callable(set_rule_active):
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.agent_pause_failed_text("RULES_UNAVAILABLE"),
                fmt.no_keyboard(),
            )
            return
        try:
            result = set_rule_active(
                wallet, paused=paused, telegram_user_id=user_id
            )
        except ApiError as exc:
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.agent_pause_failed_text(exc.code, exc.message),
                fmt.no_keyboard(),
            )
            return
        self._edit_or_send(
            chat_id,
            message_id,
            fmt.agent_rule_state_text(paused, result),
            fmt.no_keyboard(),
        )

    # ------------------------------------------------------- pending signatures
    def watch_sign(
        self,
        *,
        payout_id: str,
        user_id: int,
        chat_id: int,
        payee_name: str,
        amount_in_usdc: int,
        amount_out_cngn: int,
    ) -> None:
        """Remember a built payout so the chat hears when it settles."""

        if not payout_id:
            return
        pending = PendingSign(
            payout_id=str(payout_id),
            user_id=int(user_id),
            chat_id=int(chat_id),
            payee_name=str(payee_name or ""),
            amount_in_usdc=int(amount_in_usdc or 0),
            amount_out_cngn=int(amount_out_cngn or 0),
            created_at=float(self._now()),
        )
        with self._pending_lock:
            self.pending_signs[pending.payout_id] = pending
            # Keep the map bounded; the oldest 200 entries are dropped.
            if len(self.pending_signs) > 500:
                oldest = sorted(
                    self.pending_signs.values(), key=lambda item: item.created_at
                )[:200]
                for item in oldest:
                    self.pending_signs.pop(item.payout_id, None)

    def poll_pending_signs(self) -> int:
        """Send one chat message per watched payout that has changed state.

        The web app signs and submits; the bot never sees that request. This
        pass is what makes the receipt show up back in Telegram.
        """

        with self._pending_lock:
            pending_items = list(self.pending_signs.values())
        if not pending_items:
            return 0

        by_user: dict[int, list[PendingSign]] = {}
        for item in pending_items:
            by_user.setdefault(item.user_id, []).append(item)

        sent = 0
        for user_id, group in by_user.items():
            wallet = self.store.get(user_id)
            if wallet is None:
                with self._pending_lock:
                    for item in group:
                        self.pending_signs.pop(item.payout_id, None)
                continue
            try:
                payouts = _as_list(
                    self.api.list_payouts(wallet, telegram_user_id=user_id),
                    "payouts",
                    "items",
                )
            except ApiError:
                continue
            rows = {
                str(row.get("id")): row
                for row in payouts
                if isinstance(row, Mapping)
            }
            for item in group:
                row = rows.get(item.payout_id)
                if row is None:
                    continue
                status = str(row.get("status") or "")
                if status == "settled":
                    receipt_id = str(row.get("receipt_id") or "")
                    url = (
                        self.config.receipt_url(receipt_id) if receipt_id else None
                    )
                    self._say(
                        item.chat_id,
                        fmt.paid_text(
                            row, payee_name=item.payee_name, receipt_url=url
                        ),
                    )
                elif status == "held":
                    self._say(item.chat_id, fmt.held_text(row))
                elif status == "unknown":
                    self._say(item.chat_id, fmt.failure_text("UNKNOWN_OUTCOME"))
                elif status == "failed":
                    self._say(
                        item.chat_id,
                        fmt.failure_text(str(row.get("error_code") or "CHAIN_ERROR")),
                    )
                else:
                    # built / signed / submitted: still waiting.
                    continue
                sent += 1
                with self._pending_lock:
                    self.pending_signs.pop(item.payout_id, None)
        return sent

    def _callback_pay(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        quote_id: str,
    ) -> None:
        ref = self.quotes.get(quote_id)
        if ref is None or ref.user_id != user_id:
            self._answer(
                callback_id,
                "This quote is not available in this chat. Run /pay again.",
                alert=True,
            )
            return
        self._answer(callback_id)

        if self.store.paused(user_id):
            self.quotes.pop(quote_id, None)
            self._edit_or_send(chat_id, message_id, fmt.paused_text(), fmt.no_keyboard())
            return

        if self._now() >= ref.expires_at:
            self.quotes.pop(quote_id, None)
            self._edit_or_send(
                chat_id, message_id, fmt.expired_text(), fmt.no_keyboard()
            )
            return

        wallet = self.store.get(user_id)
        if wallet is None:
            self.quotes.pop(quote_id, None)
            self._edit_or_send(
                chat_id, message_id, fmt.unlinked_text(), fmt.connect_required_keyboard()
            )
            return

        try:
            result = self.api.create_payout(
                wallet,
                quote_id,
                auto_submit=self.config.dev_mode,
                telegram_user_id=user_id,
            )
        except ApiError as exc:
            self.quotes.pop(quote_id, None)
            if exc.code == "RULES_REQUIRED":
                self._edit_or_send(
                    chat_id,
                    message_id,
                    fmt.rules_required_text(),
                    fmt.rules_keyboard(self.config.rules_url),
                )
                return
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.failure_text(exc.code, exc.message),
                fmt.no_keyboard(),
            )
            return

        self.quotes.pop(quote_id, None)
        payout = _as_mapping(result.get("payout")) or _as_mapping(result)
        receipt = _as_mapping(result.get("receipt"))
        receipt_id = str(receipt.get("id") or payout.get("receipt_id") or "")
        status = str(payout.get("status") or "")

        if status == "settled" or receipt_id:
            url = self.config.receipt_url(receipt_id) if receipt_id else None
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.paid_text(
                    payout, payee_name=ref.payee_name, receipt_url=url
                ),
                fmt.no_keyboard(),
            )
            if url:
                self._say(chat_id, f"Receipt: {url}")
            return

        if status == "held":
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.held_text(payout),
                fmt.no_keyboard(),
            )
            return

        if status == "unknown" or payout.get("error_code") == "UNKNOWN_OUTCOME":
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.failure_text("UNKNOWN_OUTCOME"),
                fmt.no_keyboard(),
            )
            return

        if result.get("unsigned_tx") and not self.config.dev_mode:
            payout_id = str(payout.get("id") or "")
            url = (
                self.config.sign_url(payout_id)
                if payout_id
                else f"{self.config.receipt_base}/app"
            )
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.signing_text(payout, url),
                fmt.signing_keyboard(url),
            )
            self.watch_sign(
                payout_id=payout_id,
                user_id=user_id,
                chat_id=chat_id,
                payee_name=ref.payee_name,
                amount_in_usdc=int(payout.get("amount_in_usdc") or 0),
                amount_out_cngn=int(payout.get("amount_out_cngn") or 0),
            )
            return

        code = str(payout.get("error_code") or "CHAIN_ERROR")
        self._edit_or_send(
            chat_id, message_id, fmt.failure_text(code), fmt.no_keyboard()
        )

    def _callback_refresh(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        quote_id: str,
    ) -> None:
        ref = self.quotes.get(quote_id)
        if ref is None or ref.user_id != user_id:
            self._answer(
                callback_id,
                "This quote is no longer available. Run /pay again.",
                alert=True,
            )
            return
        self._answer(callback_id, "Refreshing…")
        wallet = self.store.get(user_id)
        if wallet is None:
            self.quotes.pop(quote_id, None)
            self._edit_or_send(
                chat_id, message_id, fmt.unlinked_text(), fmt.connect_required_keyboard()
            )
            return
        try:
            quote = self.api.create_quote(
                wallet,
                ref.payee_id,
                ref.amount_in_usdc,
                telegram_user_id=user_id,
            )
        except ApiError as exc:
            self.quotes.pop(quote_id, None)
            if exc.code == "RULES_REQUIRED":
                self._edit_or_send(
                    chat_id,
                    message_id,
                    fmt.rules_required_text(),
                    fmt.rules_keyboard(self.config.rules_url),
                )
                return
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.failure_text(exc.code, exc.message),
                fmt.no_keyboard(),
            )
            return
        new_id = str(quote.get("id") or "")
        if not new_id:
            self.quotes.pop(quote_id, None)
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.failure_text("CHAIN_UNAVAILABLE"),
                fmt.no_keyboard(),
            )
            return
        self.quotes.pop(quote_id, None)
        new_ref = QuoteRef(
            quote_id=new_id,
            user_id=user_id,
            chat_id=chat_id,
            message_id=message_id,
            payee_id=ref.payee_id,
            payee_name=ref.payee_name,
            payee_wallet=ref.payee_wallet,
            amount_in_usdc=int(quote.get("amount_in_usdc") or ref.amount_in_usdc),
            expires_at=fmt.parse_epoch(quote.get("expires_at"))
            or (self._now() + self.config.quote_ttl_seconds),
            amount_out_cngn=int(quote.get("amount_out_cngn") or 0),
        )
        self.quotes[new_id] = new_ref
        self._edit_or_send(
            chat_id,
            message_id,
            fmt.quote_card(
                quote,
                payee_name=new_ref.payee_name,
                payee_wallet=new_ref.payee_wallet,
                now=self._now(),
                source="POST /v1/quotes",
                stale_seconds=self.config.rate_stale_seconds,
            ),
            fmt.quote_keyboard(new_id),
        )

    def _callback_cancel(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        quote_id: str,
    ) -> None:
        ref = self.quotes.get(quote_id)
        if ref is not None and ref.user_id != user_id:
            self._answer(
                callback_id, "This quote is not available in this chat.", alert=True
            )
            return
        self.quotes.pop(quote_id, None)
        self._answer(callback_id, "Cancelled")
        self._edit_or_send(
            chat_id, message_id, fmt.cancelled_text(), fmt.no_keyboard()
        )

    def _callback_payday(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        token: str,
    ) -> None:
        session = self.paydays.get(token)
        if session is None or session.user_id != user_id:
            self._answer(
                callback_id,
                "This payday is no longer available. Run /payday again.",
                alert=True,
            )
            return
        self._answer(callback_id, "Paying…")
        self.paydays.pop(token, None)

        if self.store.paused(user_id):
            self._edit_or_send(
                chat_id, message_id, fmt.paused_text(), fmt.no_keyboard()
            )
            return

        wallet = self.store.get(user_id)
        if wallet is None:
            self._edit_or_send(
                chat_id, message_id, fmt.unlinked_text(), fmt.connect_required_keyboard()
            )
            return

        paid = 0
        failed = 0
        held = 0
        expired = 0
        receipts: list[str] = []
        failures: list[str] = []
        pending: list[dict[str, Any]] = []

        for ref in session.quotes:
            self.quotes.pop(ref.quote_id, None)
            if self._now() >= ref.expires_at:
                expired += 1
                continue
            try:
                result = self.api.create_payout(
                    wallet,
                    ref.quote_id,
                    auto_submit=self.config.dev_mode,
                    telegram_user_id=user_id,
                )
            except ApiError as exc:
                if exc.code == "RULES_REQUIRED":
                    self._edit_or_send(
                        chat_id,
                        message_id,
                        fmt.rules_required_text(),
                        fmt.rules_keyboard(self.config.rules_url),
                    )
                    return
                failed += 1
                failures.append(f"{ref.payee_name}: {exc.code}")
                continue
            payout = _as_mapping(result.get("payout")) or _as_mapping(result)
            receipt = _as_mapping(result.get("receipt"))
            status = str(payout.get("status") or "")
            receipt_id = str(receipt.get("id") or payout.get("receipt_id") or "")
            if status == "settled" or receipt_id:
                paid += 1
                if receipt_id:
                    receipts.append(self.config.receipt_url(receipt_id))
            elif status == "held":
                held += 1
                failures.append(f"{ref.payee_name}: held")
            elif status == "unknown":
                failed += 1
                failures.append(f"{ref.payee_name}: UNKNOWN_OUTCOME")
            elif status == "built" and payout.get("id"):
                payout_id = str(payout.get("id"))
                pending.append(
                    {
                        "payee_name": ref.payee_name,
                        "amount_in_usdc": int(payout.get("amount_in_usdc") or ref.amount_in_usdc),
                        "amount_out_cngn": int(payout.get("amount_out_cngn") or ref.amount_out_cngn),
                        "url": self.config.sign_url(payout_id),
                    }
                )
                self.watch_sign(
                    payout_id=payout_id,
                    user_id=user_id,
                    chat_id=chat_id,
                    payee_name=ref.payee_name,
                    amount_in_usdc=int(payout.get("amount_in_usdc") or ref.amount_in_usdc),
                    amount_out_cngn=int(payout.get("amount_out_cngn") or ref.amount_out_cngn),
                )
            else:
                failed += 1
                failures.append(
                    f"{ref.payee_name}: {payout.get('error_code') or 'failed'}"
                )

        if pending:
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.payday_sign_text(
                    pending,
                    paid=paid,
                    failed=failed,
                    held=held,
                    expired=expired,
                    failures=failures,
                ),
                fmt.payday_sign_keyboard(pending),
            )
            return

        self._edit_or_send(
            chat_id,
            message_id,
            fmt.payday_summary_text(
                paid=paid,
                failed=failed,
                held=held,
                expired=expired,
                receipts=receipts,
                failures=failures,
            ),
            fmt.no_keyboard(),
        )

    def _callback_autopay(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        token: str,
    ) -> None:
        ref = self.autopays.get(token)
        if ref is None or ref.user_id != user_id:
            self._answer(
                callback_id,
                "This vault payout is no longer available. Run /auto again.",
                alert=True,
            )
            return
        self.autopays.pop(token, None)
        if self._now() >= ref.expires_at:
            self._edit_or_send(
                chat_id, message_id, fmt.expired_text(), fmt.no_keyboard()
            )
            return
        wallet = self.store.get(user_id)
        if wallet is None:
            self._edit_or_send(
                chat_id, message_id, fmt.unlinked_text(), fmt.connect_required_keyboard()
            )
            return

        self._answer(callback_id, "Paying from the vault…")
        try:
            result = self.api.vault_pay(
                wallet,
                ref.payee_id,
                ref.amount_in_usdc,
                telegram_user_id=user_id,
            )
        except ApiError as exc:
            self._edit_or_send(
                chat_id,
                message_id,
                fmt.failure_text(exc.code, exc.message),
                fmt.no_keyboard(),
            )
            return

        data = _as_mapping(result.get("data"))
        txid = str(result.get("txid") or data.get("txid") or "")
        receipt_id = str(data.get("receipt_id") or "")
        payout = {
            "amount_in_usdc": int(data.get("amount_usdc") or ref.amount_in_usdc),
            "amount_out_cngn": int(data.get("amount_out_cngn") or 0),
            "txid": txid,
            "receipt_id": receipt_id,
            "status": "settled" if txid else "unknown",
        }
        url = self.config.receipt_url(receipt_id) if receipt_id else None
        self._edit_or_send(
            chat_id,
            message_id,
            fmt.vault_paid_text(
                payout, payee_name=ref.payee_name, receipt_url=url
            ),
            fmt.no_keyboard(),
        )

    def _callback_autopay_cancel(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        token: str,
    ) -> None:
        ref = self.autopays.get(token)
        if ref is not None and ref.user_id == user_id:
            self.autopays.pop(token, None)
        self._answer(callback_id, "Cancelled")
        self._edit_or_send(
            chat_id, message_id, fmt.cancelled_text(), fmt.no_keyboard()
        )

    def _callback_payday_cancel(
        self,
        callback_id: str,
        chat_id: int,
        user_id: int,
        message_id: int,
        token: str,
    ) -> None:
        session = self.paydays.get(token)
        if session is not None and session.user_id != user_id:
            self._answer(
                callback_id, "This payday is not available in this chat.", alert=True
            )
            return
        if session is not None:
            self.paydays.pop(token, None)
            for ref in session.quotes:
                self.quotes.pop(ref.quote_id, None)
        self._answer(callback_id, "Cancelled")
        self._edit_or_send(
            chat_id, message_id, fmt.cancelled_text(), fmt.no_keyboard()
        )

    # ----------------------------------------------------------------- helpers
    def _linked(self, chat_id: int, user_id: int) -> str | None:
        wallet = self.store.get(user_id)
        if wallet is None:
            self._say(
                chat_id,
                fmt.unlinked_text(),
                fmt.connect_required_keyboard(),
            )
            return None
        return wallet

    def _say(
        self,
        chat_id: int,
        text: str,
        reply_markup: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        try:
            return self.bot.send_message(chat_id, text, reply_markup=reply_markup)
        except TelegramError:
            return None

    def _edit_or_send(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: Mapping[str, Any] | None = None,
    ) -> None:
        if message_id:
            try:
                self.bot.edit_message_text(
                    chat_id, message_id, text, reply_markup=reply_markup
                )
                return
            except TelegramError:
                pass
        self._say(chat_id, text, reply_markup=reply_markup)

    def _answer(
        self, callback_id: str, text: str | None = None, *, alert: bool = False
    ) -> None:
        if not callback_id:
            return
        try:
            self.bot.answer_callback_query(
                callback_id, text=text, show_alert=alert
            )
        except TelegramError:
            pass

    def _payees(self, wallet: str, user_id: int) -> list[dict[str, Any]]:
        return _as_list(
            self.api.list_payees(wallet, telegram_user_id=user_id),
            "payees",
            "items",
        )

    def _resolve_payee(
        self,
        wallet: str,
        payees: Sequence[Mapping[str, Any]],
        target: str,
        user_id: int,
    ) -> Mapping[str, Any]:
        names = [str(p.get("name") or "") for p in payees]
        if not target:
            if len(payees) == 1:
                return payees[0]
            raise _PayeeResolutionError(fmt.payee_needed_text(names))

        if BASE58_RE.match(target):
            for payee in payees:
                if str(payee.get("wallet") or "") == target:
                    return payee
            return self.api.create_payee(
                wallet,
                fmt.short_wallet(target),
                target,
                telegram_user_id=user_id,
            )

        lowered = target.casefold()
        exact = [
            p for p in payees if str(p.get("name") or "").casefold() == lowered
        ]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise _PayeeResolutionError(
                f"Several payees are named {target}. Use a wallet address instead.\n\n"
                "No money moved."
            )
        prefix = [
            p
            for p in payees
            if str(p.get("name") or "").casefold().startswith(lowered)
        ]
        if len(prefix) == 1:
            return prefix[0]
        if len(prefix) > 1:
            matched = ", ".join(str(p.get("name") or "") for p in prefix[:10])
            raise _PayeeResolutionError(
                f"Several payees match {target}: {matched}\n"
                "Be more specific.\n\nNo money moved."
            )
        raise _PayeeResolutionError(fmt.payee_not_found_text(target, names))

    def _quote_for(
        self,
        chat_id: int,
        user_id: int,
        wallet: str,
        payee: Mapping[str, Any],
        amount_in_usdc: int,
    ) -> None:
        try:
            quote = self.api.create_quote(
                wallet,
                str(payee.get("id") or ""),
                amount_in_usdc,
                telegram_user_id=user_id,
            )
        except ApiError as exc:
            if exc.code == "RULES_REQUIRED":
                self._rules_required(chat_id)
                return
            self._say(chat_id, fmt.failure_text(exc.code, exc.message))
            return
        quote_id = str(quote.get("id") or "")
        if not quote_id:
            self._say(chat_id, fmt.failure_text("CHAIN_UNAVAILABLE"))
            return
        expires_at = fmt.parse_epoch(quote.get("expires_at")) or (
            self._now() + self.config.quote_ttl_seconds
        )
        ref = QuoteRef(
            quote_id=quote_id,
            user_id=user_id,
            chat_id=chat_id,
            message_id=0,
            payee_id=str(payee.get("id") or ""),
            payee_name=str(payee.get("name") or ""),
            payee_wallet=str(payee.get("wallet") or ""),
            amount_in_usdc=int(quote.get("amount_in_usdc") or amount_in_usdc),
            expires_at=expires_at,
            amount_out_cngn=int(quote.get("amount_out_cngn") or 0),
        )
        self.quotes[quote_id] = ref
        self._prune_quotes()
        sent = self._say(
            chat_id,
            fmt.quote_card(
                quote,
                payee_name=ref.payee_name,
                payee_wallet=ref.payee_wallet,
                now=self._now(),
                source="POST /v1/quotes",
                stale_seconds=self.config.rate_stale_seconds,
            ),
            fmt.quote_keyboard(quote_id),
        )
        ref.message_id = int((sent or {}).get("message_id") or 0)

    def _payee_name(
        self, wallet: str, payee_id: Any, user_id: int
    ) -> str | None:
        if not payee_id:
            return None
        try:
            payees = self._payees(wallet, user_id)
        except ApiError:
            return None
        for payee in payees:
            if str(payee.get("id")) == str(payee_id):
                return str(payee.get("name") or "")
        return None

    def _prune_quotes(self) -> None:
        now = self._now()
        if len(self.quotes) <= QUOTE_CACHE_LIMIT:
            stale = [
                key
                for key, ref in self.quotes.items()
                if ref.expires_at + 3600 < now
            ]
            for key in stale:
                self.quotes.pop(key, None)
            return
        ordered = sorted(self.quotes.items(), key=lambda item: item[1].expires_at)
        for key, _ in ordered[: len(self.quotes) - QUOTE_CACHE_LIMIT]:
            self.quotes.pop(key, None)

    def _forget_user(self, user_id: int) -> None:
        for key in [k for k, ref in self.quotes.items() if ref.user_id == user_id]:
            self.quotes.pop(key, None)
        for token in [
            t for t, session in self.paydays.items() if session.user_id == user_id
        ]:
            self.paydays.pop(token, None)
        for token in [
            t for t, ref in self.agent_actions.items() if ref.user_id == user_id
        ]:
            self.agent_actions.pop(token, None)
        self.conversations.pop(user_id, None)
        self._forget_connects(user_id)

    def _now(self) -> int:
        try:
            return int(self._clock())
        except (TypeError, ValueError):
            return _epoch_now()

    def close(self) -> None:
        """Close the bot-owned link client, never the shared API client."""

        link_api = getattr(self, "link_api", None)
        if link_api is None or link_api is self.api:
            return
        close = getattr(link_api, "close", None)
        if callable(close):
            close()


def _chat_id(message: Mapping[str, Any]) -> int | None:
    chat = _as_mapping(message.get("chat"))
    value = chat.get("id")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _user_id(message: Mapping[str, Any]) -> int | None:
    sender = _as_mapping(message.get("from"))
    value = sender.get("id")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _latest(payouts: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    if not payouts:
        raise ValueError("no payouts")
    best = payouts[0]
    best_at = fmt.parse_epoch(best.get("created_at")) or 0
    for payout in payouts[1:]:
        at = fmt.parse_epoch(payout.get("created_at")) or 0
        if at >= best_at:
            best = payout
            best_at = at
    return best


def _last_amount_by_payee(
    payouts: Sequence[Mapping[str, Any]],
) -> dict[str, int]:
    ordered = sorted(
        payouts,
        key=lambda p: fmt.parse_epoch(p.get("created_at")) or 0,
    )
    latest: dict[str, int] = {}
    for payout in ordered:
        if str(payout.get("status") or "") != "settled":
            # /payday repeats money that actually moved, not a failed or
            # unsigned attempt.
            continue
        payee_id = payout.get("payee_id")
        amount = int(payout.get("amount_in_usdc") or 0)
        if payee_id and amount > 0:
            latest[str(payee_id)] = amount
    return latest


def _epoch_now() -> int:
    import time

    return int(time.time())


__all__ = [
    "ApiClient",
    "ApiError",
    "BASE58_RE",
    "HttpApiClient",
    "LinkApi",
    "LinkClient",
    "TelegramApp",
    "parse_usdc_amount",
]

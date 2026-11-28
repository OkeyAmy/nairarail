"""Fakes for the Bot API and the NairaRail API.

The fakes record every call and return contract-shaped payloads, so handler tests
can assert both what the user saw and what the API was (or was not) asked to do.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from backend.telegram.client import BotClient
from backend.telegram.config import TelegramConfig
from backend.telegram.handlers import ApiError, TelegramApp
from backend.telegram.store import TelegramStore

WALLET_A = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"
WALLET_B = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
WALLET_C = "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg"
DESK = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"

#: The fake desk's rate. It is deliberately not a round retail number: tests
#: must render whatever the API returns, not a number baked into the bot.
RATE_MICRO = 1_537_250_000
SPREAD_BPS = 200


def cngn_for(amount_in_usdc: int) -> int:
    """Base units out at :data:`RATE_MICRO`, floored like the desk."""

    return int(amount_in_usdc) * RATE_MICRO // 1_000_000


def iso_at(epoch: int) -> str:
    return (
        datetime.fromtimestamp(int(epoch), tz=timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


USER = 7001
CHAT = 7001
OTHER_USER = 7002
OTHER_CHAT = 7002


class Clock:
    def __init__(self, now: int = 1_700_000_000) -> None:
        self.now = int(now)

    def __call__(self) -> float:
        return float(self.now)

    def advance(self, seconds: int) -> None:
        self.now += int(seconds)


class FakeBotTransport:
    """In-memory Bot API. Same envelope shape as Telegram's HTTP response."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.updates: list[dict[str, Any]] = []
        self._message_id = 1000

    def __call__(self, method: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        data = dict(payload)
        self.calls.append((method, data))
        if method == "getUpdates":
            return {"ok": True, "result": list(self.updates)}
        if method == "sendMessage":
            self._message_id += 1
            return {
                "ok": True,
                "result": {
                    "message_id": self._message_id,
                    "date": 1_700_000_000,
                    "chat": {"id": data.get("chat_id"), "type": "private"},
                    "text": data.get("text"),
                },
            }
        if method == "editMessageText":
            return {
                "ok": True,
                "result": {
                    "message_id": data.get("message_id"),
                    "chat": {"id": data.get("chat_id")},
                    "text": data.get("text"),
                },
            }
        if method == "answerCallbackQuery":
            return {"ok": True, "result": True}
        if method == "setMyCommands":
            return {"ok": True, "result": True}
        return {"ok": True, "result": True}

    # ------------------------------------------------------------- assertions
    def payloads(self, method: str) -> list[dict[str, Any]]:
        return [payload for name, payload in self.calls if name == method]

    def sent_texts(self) -> list[str]:
        return [str(item.get("text") or "") for item in self.payloads("sendMessage")]

    def edited_texts(self) -> list[str]:
        return [str(item.get("text") or "") for item in self.payloads("editMessageText")]

    def sent_markup(self) -> list[Any]:
        return [item.get("reply_markup") for item in self.payloads("sendMessage")]

    def edited_markup(self) -> list[Any]:
        return [item.get("reply_markup") for item in self.payloads("editMessageText")]

    def method_names(self) -> list[str]:
        return [name for name, _ in self.calls]


class FakeApi:
    """Contract-shaped fake for ``HttpApiClient``.

    It also implements the B9 link endpoints so ``TelegramApp`` can use one fake
    for both clients, exactly as production does when ``LinkClient`` is injected.
    """

    def __init__(self, clock: Clock | None = None) -> None:
        self.clock = clock or Clock()
        self.payees: list[dict[str, Any]] = []
        self.payouts: list[dict[str, Any]] = []
        self.quotes: dict[str, dict[str, Any]] = {}
        self.rules: list[dict[str, Any]] = []
        self.errors: dict[str, ApiError] = {}
        self.payout_error: ApiError | None = None
        self.payout_status = "settled"
        self.payout_error_code: str | None = None
        self.unsigned_tx: str | None = None
        self.receipt_id: str | None = None
        self.rate_micro = RATE_MICRO
        self.spread_bps = SPREAD_BPS
        self.rate_source = "fixed"
        self.rate_at = self.clock.now
        self.rate_stale = False
        self.rate_expires_at = self.clock.now + 45
        self.link_codes: dict[str, dict[str, Any]] = {}
        self.link_seq = 0
        self.approve_supported = True
        self.approve_error: ApiError | None = None
        self.chat_response: dict[str, Any] = {
            "ok": True,
            "conversation_id": "conv_1",
            "reply": "Ask me to quote a payout, set rules, pause or resume.",
            "action": None,
            "model": "fake-model",
        }
        self.rule_paused = False
        self.rule_seq = 0
        self.desk = {
            "usdc": 1_000_000_000,
            "cngn": 100_000_000_000_000,
            "rate_micro": self.rate_micro,
            "spread_bps": self.spread_bps,
            "max_usdc": 5_000_000,
            "paused": False,
            "updated_at": iso_at(self.clock.now),
        }
        self.config_data = {
            "cluster": "devnet",
            "usdc_mint": WALLET_B,
            "cngn_mint": WALLET_C,
            "mints": {"usdc": WALLET_B, "cngn": WALLET_C},
            "desk": DESK,
            "dev_mode": True,
            "max_payout_usdc": 5_000_000,
            "weekly_cap_usdc": 20_000_000,
            "rate_micro": self.rate_micro,
            "spread_bps": self.spread_bps,
            "version": "0.1.0",
        }
        self.calls: list[tuple[Any, ...]] = []
        #: Every call's (method, telegram_user_id, payer) auth context.
        self.auth_calls: list[tuple[str, int | None, str | None]] = []
        self._quote_seq = 0
        self._payout_seq = 0

    # ------------------------------------------------------------- utilities
    def out_for(self, amount_in_usdc: int) -> int:
        return int(amount_in_usdc) * int(self.rate_micro) // 1_000_000

    def fail(self, method: str, code: str, message: str = "failed") -> None:
        self.errors[method] = ApiError(code, message)

    def add_payee(
        self,
        name: str,
        wallet: str = WALLET_A,
        *,
        payee_id: str | None = None,
        allowlisted: bool = True,
    ) -> dict[str, Any]:
        payee = {
            "id": payee_id or f"payee_{len(self.payees) + 1}",
            "name": name,
            "wallet": wallet,
            "allowlisted": allowlisted,
            "created_at": "2026-11-01T00:00:00Z",
        }
        self.payees.append(payee)
        return payee

    def add_payout(
        self,
        *,
        payout_id: str,
        payee_id: str,
        amount_in_usdc: int,
        status: str = "settled",
        receipt_id: str | None = None,
        created_at: str = "2026-11-20T10:00:00Z",
        error_code: str | None = None,
    ) -> dict[str, Any]:
        payout = {
            "id": payout_id,
            "quote_id": "q_old",
            "payer": WALLET_A,
            "payee_id": payee_id,
            "amount_in_usdc": amount_in_usdc,
            "amount_out_cngn": self.out_for(amount_in_usdc),
            "status": status,
            "txid": f"tx_{payout_id}" if status in {"settled", "submitted"} else None,
            "receipt_id": receipt_id,
            "error_code": error_code,
            "created_at": created_at,
            "updated_at": created_at,
        }
        self.payouts.append(payout)
        return payout

    def _raise(self, method: str) -> None:
        error = self.errors.get(method)
        if error is not None:
            raise error

    # -------------------------------------------------------------- endpoints
    def config(
        self, *, telegram_user_id: int | None = None
    ) -> Mapping[str, Any]:
        self.calls.append(("config",))
        self.auth_calls.append(("config", telegram_user_id, None))
        self._raise("config")
        return dict(self.config_data)

    def desk_state(
        self,
        *,
        payer: str | None = None,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        self.calls.append(("desk_state",))
        self.auth_calls.append(("desk_state", telegram_user_id, payer))
        self._raise("desk_state")
        return dict(self.desk)

    def rate(self, *, telegram_user_id: int | None = None) -> Mapping[str, Any]:
        self.calls.append(("rate",))
        self.auth_calls.append(("rate", telegram_user_id, None))
        self._raise("rate")
        payload: dict[str, Any] = {
            "rate_micro": self.rate_micro,
            "source": self.rate_source,
            "at": self.rate_at,
            "at_iso": iso_at(self.rate_at),
        }
        if self.rate_expires_at is not None:
            payload["expires_at"] = self.rate_expires_at
            payload["expires_at_iso"] = iso_at(self.rate_expires_at)
        if self.rate_stale is not None:
            payload["stale"] = bool(self.rate_stale)
        return payload

    def list_payees(
        self, payer: str, *, telegram_user_id: int | None = None
    ) -> list[dict[str, Any]]:
        self.calls.append(("list_payees", payer))
        self.auth_calls.append(("list_payees", telegram_user_id, payer))
        self._raise("list_payees")
        return [dict(payee) for payee in self.payees]

    def create_payee(
        self,
        payer: str,
        name: str,
        wallet: str,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        self.calls.append(("create_payee", payer, name, wallet))
        self.auth_calls.append(("create_payee", telegram_user_id, payer))
        self._raise("create_payee")
        return dict(self.add_payee(name, wallet))

    def create_quote(
        self,
        payer: str,
        payee_id: str,
        amount_in_usdc: int,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        self.calls.append(("create_quote", payer, payee_id, amount_in_usdc))
        self.auth_calls.append(("create_quote", telegram_user_id, payer))
        self._raise("create_quote")
        self._quote_seq += 1
        amount_out = self.out_for(int(amount_in_usdc))
        quote = {
            "id": f"q_{self._quote_seq}",
            "payer": payer,
            "payee_id": payee_id,
            "amount_in_usdc": int(amount_in_usdc),
            "rate_micro": self.rate_micro,
            "amount_out_cngn": amount_out,
            "min_out_cngn": amount_out * 9950 // 10_000,
            "fee_usdc": 0,
            "spread_bps": self.spread_bps,
            "expires_at": self.clock.now + 45,
            "desk": DESK,
            "status": "live",
            "created_at": iso_at(self.clock.now),
        }
        self.quotes[quote["id"]] = quote
        return dict(quote)

    def create_payout(
        self,
        payer: str,
        quote_id: str,
        *,
        auto_submit: bool = False,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        self.calls.append(("create_payout", payer, quote_id, bool(auto_submit)))
        self.auth_calls.append(("create_payout", telegram_user_id, payer))
        if self.payout_error is not None:
            raise self.payout_error
        quote = self.quotes.get(quote_id, {})
        self._payout_seq += 1
        payout_id = f"py_{self._payout_seq}"
        receipt_id = self.receipt_id or f"rcpt_{self._payout_seq}"
        if self.payout_status != "settled":
            receipt_id = None
        payout = {
            "id": payout_id,
            "quote_id": quote_id,
            "payer": payer,
            "payee_id": quote.get("payee_id", "payee_1"),
            "amount_in_usdc": int(quote.get("amount_in_usdc") or 0),
            "amount_out_cngn": int(quote.get("amount_out_cngn") or 0),
            "status": self.payout_status,
            "txid": f"tx_{payout_id}" if self.payout_status == "settled" else None,
            "receipt_id": receipt_id,
            "error_code": self.payout_error_code,
            "created_at": "2026-11-28T09:01:00Z",
            "updated_at": "2026-11-28T09:01:00Z",
        }
        self.payouts.append(payout)
        response: dict[str, Any] = {"payout": payout, "unsigned_tx": self.unsigned_tx}
        if receipt_id:
            response["receipt"] = {
                "id": receipt_id,
                "payout_id": payout_id,
                "txid": payout["txid"],
                "memo_hash": "ab" * 32,
                "memo": "{}",
                "legs": [],
                "slot": 1,
                "verified": True,
            }
        return response

    def list_payouts(
        self, payer: str, *, telegram_user_id: int | None = None
    ) -> list[dict[str, Any]]:
        self.calls.append(("list_payouts", payer))
        self.auth_calls.append(("list_payouts", telegram_user_id, payer))
        self._raise("list_payouts")
        return [dict(payout) for payout in self.payouts]

    def get_rules(
        self, payer: str, *, telegram_user_id: int | None = None
    ) -> list[dict[str, Any]]:
        self.calls.append(("get_rules", payer))
        self.auth_calls.append(("get_rules", telegram_user_id, payer))
        self._raise("get_rules")
        return [dict(rule) for rule in self.rules]

    def chat(
        self,
        payer: str,
        message: str,
        *,
        conversation_id: str | None = None,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        self.calls.append(("chat", payer, message, conversation_id))
        self.auth_calls.append(("chat", telegram_user_id, payer))
        self._raise("chat")
        payload = dict(self.chat_response)
        payload.setdefault("ok", True)
        if not payload.get("conversation_id"):
            payload["conversation_id"] = conversation_id or "conv_1"
        return payload

    def vault_status(
        self, *, telegram_user_id: int | None = None
    ) -> Mapping[str, Any]:
        self.calls.append(("vault_status",))
        self.auth_calls.append(("vault_status", telegram_user_id, None))
        return {
            "ok": True,
            "configured": True,
            "mandate": "7XwNTpt5CFC7Z7S9US2Uts3C9yzH5XWPE6etYznZnn8",
            "owner": WALLET_A,
            "vault_token": "8Ps36wCPTT1jB5Qf5QNnNkEXEnpvNzinD6jzUdwKAU4G",
        }

    def vault_pay(
        self,
        payer: str,
        payee_id: str,
        amount_in_usdc: int,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        self.calls.append(("vault_pay", payer, payee_id, int(amount_in_usdc)))
        self.auth_calls.append(("vault_pay", telegram_user_id, payer))
        self._raise("vault_pay")
        return {
            "ok": True,
            "action": "paid",
            "code": "OK",
            "txid": "vault_tx_1",
            "data": {
                "amount_usdc": int(amount_in_usdc),
                "amount_out_cngn": self.out_for(amount_in_usdc),
                "receipt_id": "rcpt_vault_1",
                "payee_id": payee_id,
            },
        }

    def create_rule(
        self,
        payer: str,
        proposal: Mapping[str, Any],
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        self.calls.append(("create_rule", payer, dict(proposal)))
        self.auth_calls.append(("create_rule", telegram_user_id, payer))
        self._raise("create_rule")
        self.rule_seq += 1
        rule = {
            "id": f"rule_{self.rule_seq + 10}",
            "payer": payer,
            "per_payout_cap_usdc": int(proposal.get("per_payout_cap_usdc") or 0),
            "weekly_cap_usdc": int(proposal.get("weekly_cap_usdc") or 0),
            "min_rate_micro": int(proposal.get("min_rate_micro") or 0),
            "approval_threshold_usdc": int(
                proposal.get("approval_threshold_usdc") or 0
            ),
            "payee_allowlist": list(proposal.get("payee_allowlist") or []),
            "expires_at": proposal.get("expires_at"),
            "version": self.rule_seq,
            "signature": None,
            "created_at": "2026-11-28T09:00:00Z",
            "active": True,
        }
        self.rules.append(rule)
        return dict(rule)

    def set_rule_active(
        self,
        payer: str,
        *,
        paused: bool,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        self.calls.append(("set_rule_active", payer, bool(paused)))
        self.auth_calls.append(("set_rule_active", telegram_user_id, payer))
        self._raise("set_rule_active")
        self.rule_paused = bool(paused)
        return {
            "ok": True,
            "active": not bool(paused),
            "paused": bool(paused),
        }

    def approve_payout(
        self,
        payer: str,
        payout_id: str,
        *,
        telegram_user_id: int | None = None,
    ) -> Mapping[str, Any]:
        self.calls.append(("approve_payout", payer, payout_id))
        self.auth_calls.append(("approve_payout", telegram_user_id, payer))
        if self.approve_error is not None:
            raise self.approve_error
        if not self.approve_supported:
            raise ApiError(
                "APPROVAL_FLOW_DISABLED",
                "the API does not expose an approve endpoint",
            )
        payout = next(
            (item for item in self.payouts if str(item.get("id")) == payout_id), None
        )
        if payout is None:
            raise ApiError("NOT_FOUND", "no such payout", status=404)
        receipt_id = self.receipt_id or f"rcpt_{payout_id}"
        payout.update(
            {
                "status": "settled",
                "txid": f"tx_{payout_id}",
                "receipt_id": receipt_id,
            }
        )
        return {
            "payout": dict(payout),
            "receipt": {
                "id": receipt_id,
                "payout_id": payout_id,
                "txid": payout["txid"],
                "memo_hash": "cd" * 32,
                "memo": "{}",
                "legs": [],
                "slot": 1,
                "verified": True,
            },
        }

    # ------------------------------------------------------------------- link
    def create_link_code(self, telegram_user_id: int) -> Mapping[str, Any]:
        self.calls.append(("create_link_code", int(telegram_user_id)))
        self._raise("create_link_code")
        self.link_seq += 1
        code = f"LK{self.link_seq:04d}"
        record = {
            "code": code,
            "url": f"https://nr.test/link?code={code}",
            "expires_at": self.clock.now + 600,
            "telegram_user_id": int(telegram_user_id),
            "wallet": None,
        }
        self.link_codes[code] = record
        return {key: record[key] for key in ("code", "url", "expires_at")}

    def link_status(
        self, code: str, *, telegram_user_id: int | None = None
    ) -> Mapping[str, Any]:
        self.calls.append(("link_status", str(code)))
        self.auth_calls.append(("link_status", telegram_user_id, None))
        self._raise("link_status")
        record = self.link_codes.get(str(code))
        if record is None:
            # B9 answers 404 for an unknown or malformed code.
            raise ApiError("NOT_FOUND", "No such link code.", status=404)
        wallet = record.get("wallet")
        payload: dict[str, Any] = {
            "linked": bool(wallet),
            "wallet": wallet,
            "expired": bool(record.get("expired")),
            "used": bool(record.get("used")),
        }
        if record.get("telegram_user_id") is not None:
            payload["telegram_user_id"] = record["telegram_user_id"]
        return payload

    def complete_link(self, code: str, wallet: str) -> None:
        """Simulate the user signing the message on the web page."""

        record = self.link_codes.setdefault(
            str(code),
            {
                "code": str(code),
                "url": f"https://nr.test/link?code={code}",
                "expires_at": self.clock.now + 600,
                "telegram_user_id": None,
                "wallet": None,
            },
        )
        record["wallet"] = wallet
        record["used"] = True


@dataclass
class Harness:
    app: TelegramApp
    bot: BotClient
    transport: FakeBotTransport
    api: FakeApi
    store: TelegramStore
    config: TelegramConfig
    clock: Clock

    def send(self, text: str, *, user_id: int = USER, chat_id: int | None = None) -> bool:
        return self.app.handle_update(
            message_update(1, text, user_id=user_id, chat_id=chat_id or user_id)
        )

    def callback(
        self,
        data: str,
        *,
        user_id: int = USER,
        chat_id: int | None = None,
        message_id: int = 10,
    ) -> bool:
        return self.app.handle_update(
            callback_update(
                1,
                data,
                user_id=user_id,
                chat_id=chat_id or user_id,
                message_id=message_id,
            )
        )


def make_harness(
    *,
    clock: Clock | None = None,
    config: TelegramConfig | None = None,
    api: FakeApi | None = None,
    transport: FakeBotTransport | None = None,
    store: TelegramStore | None = None,
) -> Harness:
    clock = clock or Clock()
    transport = transport or FakeBotTransport()
    store = store or TelegramStore(":memory:")
    api = api or FakeApi(clock)
    config = config or TelegramConfig(
        bot_token="test-token",
        api_url="http://127.0.0.1:8790",
        public_url="https://nr.test",
        dev_mode=True,
        rate_capacity=100,
        rate_refill_seconds=0.001,
    )
    client = BotClient("test-token", transport=transport)
    app = TelegramApp(client, store, api, config, clock=clock)
    return Harness(app, client, transport, api, store, config, clock)


def message_update(
    update_id: int,
    text: str,
    *,
    user_id: int = USER,
    chat_id: int | None = None,
) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 1_700_000_000,
            "chat": {"id": chat_id if chat_id is not None else user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "text": text,
        },
    }


def callback_update(
    update_id: int,
    data: str,
    *,
    user_id: int = USER,
    chat_id: int | None = None,
    message_id: int = 10,
) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb_{update_id}",
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "chat_instance": "1",
            "data": data,
            "message": {
                "message_id": message_id,
                "date": 1_700_000_000,
                "chat": {
                    "id": chat_id if chat_id is not None else user_id,
                    "type": "private",
                },
                "text": "quote",
            },
        },
    }


#: Commonly used quote text fields.
SAMPLE_RULE: dict[str, Any] = {
    "id": "rule_1",
    "payer": WALLET_A,
    "per_payout_cap_usdc": 5_000_000,
    "weekly_cap_usdc": 20_000_000,
    "min_rate_micro": RATE_MICRO - 1_000_000,
    "approval_threshold_usdc": 10_000_000,
    "payee_allowlist": ["payee_1", "payee_2"],
    "expires_at": 1_800_000_000,
    "version": 3,
    "signature": "sig",
    "created_at": "2026-11-01T00:00:00Z",
    "active": True,
}


__all__ = [
    "CHAT",
    "Clock",
    "DESK",
    "FakeApi",
    "FakeBotTransport",
    "Harness",
    "OTHER_CHAT",
    "OTHER_USER",
    "RATE_MICRO",
    "SAMPLE_RULE",
    "SPREAD_BPS",
    "USER",
    "WALLET_A",
    "WALLET_B",
    "WALLET_C",
    "callback_update",
    "cngn_for",
    "iso_at",
    "make_harness",
    "message_update",
]

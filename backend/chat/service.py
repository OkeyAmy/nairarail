"""The conversational agent.

``ChatService.handle`` is the whole contract:

* five deterministic commands answer from the store/desk without a model;
* everything else goes to an OpenAI-compatible model with a strict JSON
  response, then every action is re-validated here;
* an action is only ever a **card**. This module never calls
  ``create_quote``, ``create_payout``, ``create_rule`` or any chain/desk
  submit function. The browser or bot confirms through the existing endpoints.

Failure discipline:

* missing model / quota / transport error / invalid model JSON ->
  ``MODEL_UNAVAILABLE`` with a deterministic reply and no action;
* an action that names an unknown payee, uses a bad amount, omits a required
  cap, or uses a number the user did not state -> a plain question, no action;
* model output that violates the schema (unknown action type, unknown field) ->
  ``MODEL_UNAVAILABLE``, no action.

Conversation history is the last :data:`HISTORY_LIMIT` stored messages, scoped
by payer in the store. The API key is never included in a prompt, a result or a
log line.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

import httpx

from ..agent.llm import (
    CODE_MODEL_ERROR,
    CODE_MODEL_INVALID_RESPONSE,
    CODE_MODEL_NOT_CONFIGURED,
    LLMError,
    ModelConfig,
)
from ..api.services import check_caps, get_desk_state
from ..config import Config
from ..core.errors import NairaError
from ..core.store import Store
from .prompts import (
    ACTION_TYPES,
    HISTORY_LIMIT,
    build_messages,
    fact_sheet,
    format_rate,
    format_usdc,
)
from .store import (
    ROLE_ASSISTANT,
    ROLE_USER,
    ChatMessageStore,
    new_conversation_id,
    valid_conversation_id,
)

MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
VALIDATION = "VALIDATION"
NOT_FOUND = "NOT_FOUND"

MAX_MESSAGE_CHARS = 4000
MAX_REPLY_CHARS = 2000
MICRO = 1_000_000

COMMANDS = ("rate", "rules", "payees", "receipts", "help")

_MODEL_ACTION_FIELDS: dict[str, frozenset[str]] = {
    "quote": frozenset({"type", "payee_id", "amount_usdc", "expires_at"}),
    "pay": frozenset({"type", "payee_id", "amount_usdc", "expires_at"}),
    "set_rules": frozenset(
        {
            "type",
            "per_payout_cap_usdc",
            "weekly_cap_usdc",
            "min_rate_micro",
            "approval_threshold_usdc",
            "expires_at",
        }
    ),
    "pause": frozenset({"type"}),
    "resume": frozenset({"type"}),
}

_HELP_RE = re.compile(
    r"^\s*(?:hi|hello|hey|what can you do|what do you do|who are you|help|how does this work)\b",
    re.IGNORECASE,
)
_COMMAND_RE = re.compile(r"^\s*/?([a-zA-Z]+)")
_LEAD_RE = re.compile(
    r"^(?:what(?:'s| is)|whats|show|tell me|list|check|get)\s+", re.IGNORECASE
)
_FILLER_RE = re.compile(
    r"^(?:the|my|me|current|live|today'?s)\s+", re.IGNORECASE
)
_CLAIM_RE = re.compile(
    r"\b(?:i(?:'ve| have)?\s+(?:sent|paid|transferred|created|signed|paused|resumed)"
    r"|payment (?:was )?(?:sent|completed)|money (?:was )?sent"
    r"|the rule (?:is|has been) created)\b",
    re.IGNORECASE,
)


class ChatError(Exception):
    """A request-level problem the router turns into a typed JSON error."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 400,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.detail = dict(detail) if detail else None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "code": self.code,
            "message": self.message,
        }
        if self.detail is not None:
            payload["detail"] = self.detail
        return payload


class _ModelOutputError(Exception):
    """The model did not follow the JSON contract. Fails closed."""


class _ActionProblem(Exception):
    """A user-facing problem with an otherwise valid action card."""


@dataclass(frozen=True, slots=True)
class ChatResult:
    ok: bool
    conversation_id: str
    reply: str
    action: dict[str, Any] | None = None
    model: str | None = None
    code: str | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": self.ok,
            "conversation_id": self.conversation_id,
            "reply": self.reply,
            "action": dict(self.action) if self.action is not None else None,
            "model": self.model,
        }
        if self.code:
            payload["code"] = self.code
        if self.message:
            payload["message"] = self.message
        return payload


# --------------------------------------------------------------------- model
class ChatModel:
    """Minimal OpenAI-compatible JSON-mode client.

    Unlike :class:`backend.agent.llm.LLMClient`, this asks for a JSON object
    instead of a tool call. The retry policy is the same: HTTP 429 and 5xx only,
    never a timeout (a retry could double the wall-clock budget).
    """

    def __init__(
        self,
        config: ModelConfig | None = None,
        *,
        client: httpx.Client | None = None,
        sleep=None,
    ) -> None:
        self.config = config or ModelConfig.from_env()
        self.model = self.config.model or None
        self._client = client
        self._sleep = sleep or time.sleep

    # ------------------------------------------------------------------ request
    def complete(self, messages: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        if not self.config.configured:
            missing = [
                name
                for name, value in (
                    ("MODEL_API_BASE_URL", self.config.base_url),
                    ("MODEL_API_KEY", self.config.api_key),
                    ("MODEL_NAME", self.config.model),
                )
                if not value
            ]
            raise LLMError(
                CODE_MODEL_NOT_CONFIGURED,
                "model is not configured; refusing to invent an answer",
                {"missing": missing, "provider": self.config.provider},
            )

        payload = {
            "model": self.config.model,
            "messages": list(messages),
            "temperature": 0.0,
            "max_tokens": int(self.config.max_output_tokens),
            "response_format": {"type": "json_object"},
        }
        headers = {
            "authorization": f"Bearer {self.config.api_key}",
            "content-type": "application/json",
            "accept": "application/json",
        }

        client = self._client
        owned = False
        if client is None:
            client = httpx.Client(timeout=self.config.timeout_s)
            owned = True

        attempts = 0
        statuses: list[int] = []
        try:
            while True:
                attempts += 1
                try:
                    response = client.post(
                        self.config.chat_url, json=payload, headers=headers
                    )
                except httpx.TimeoutException as exc:
                    raise LLMError(
                        CODE_MODEL_ERROR,
                        "model request timed out",
                        {"model": self.config.model, "timeout_s": self.config.timeout_s},
                    ) from exc
                except httpx.HTTPError as exc:
                    raise LLMError(
                        CODE_MODEL_ERROR,
                        "model request failed",
                        {"model": self.config.model, "error": type(exc).__name__},
                    ) from exc

                status = response.status_code
                retryable = status == 429 or 500 <= status <= 599
                if not retryable:
                    break
                statuses.append(status)
                if len(statuses) > self.config.max_retries:
                    raise LLMError(
                        CODE_MODEL_ERROR,
                        f"model returned HTTP {status} after {attempts} attempts",
                        {
                            "status": status,
                            "attempts": attempts,
                            "statuses": list(statuses),
                        },
                    )
                self._sleep(self.config.retry_backoff_s * (2 ** (len(statuses) - 1)))
        finally:
            if owned:
                client.close()

        try:
            body = response.json()
        except ValueError as exc:
            raise LLMError(
                CODE_MODEL_INVALID_RESPONSE,
                "model returned a non-JSON body",
                {"model": self.config.model, "status": response.status_code},
            ) from exc

        if response.status_code >= 400:
            message = ""
            if isinstance(body, Mapping):
                error = body.get("error")
                if isinstance(error, Mapping):
                    message = str(error.get("message") or "")
                elif error is not None:
                    message = str(error)
                if not message:
                    message = str(body.get("message") or "")
            raise LLMError(
                CODE_MODEL_ERROR,
                f"model returned HTTP {response.status_code}",
                {
                    "model": self.config.model,
                    "status": response.status_code,
                    "message": _redact(message, self.config.api_key)[:300],
                },
            )

        content = _content_from_body(body)
        if isinstance(content, Mapping):
            return dict(content)
        if not isinstance(content, str) or not content.strip():
            raise LLMError(
                CODE_MODEL_INVALID_RESPONSE,
                "model returned no content",
                {"model": self.config.model},
            )
        try:
            decoded = json.loads(content)
        except ValueError as exc:
            raise LLMError(
                CODE_MODEL_INVALID_RESPONSE,
                "model content is not valid JSON",
                {"model": self.config.model, "error": str(exc)},
            ) from exc
        if not isinstance(decoded, Mapping):
            raise LLMError(
                CODE_MODEL_INVALID_RESPONSE,
                "model JSON is not an object",
                {"model": self.config.model},
            )
        return dict(decoded)


def _content_from_body(body: Any) -> Any:
    if not isinstance(body, Mapping):
        raise LLMError(
            CODE_MODEL_INVALID_RESPONSE,
            "model returned an unexpected body",
        )
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMError(CODE_MODEL_INVALID_RESPONSE, "model returned no choices")
    choice = choices[0]
    message = choice.get("message") if isinstance(choice, Mapping) else None
    if not isinstance(message, Mapping):
        raise LLMError(CODE_MODEL_INVALID_RESPONSE, "model returned no message")
    return message.get("content")


def _redact(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "<redacted>")
    return text


# ------------------------------------------------------------------- service
class ChatService:
    """Deterministic commands, then a strictly validated model action."""

    def __init__(
        self,
        store: Store,
        config: Config,
        *,
        chat_store: ChatMessageStore | None = None,
        desk: Any | None = None,
        llm: Any | None = None,
        model_config: ModelConfig | None = None,
        now: int | None = None,
    ) -> None:
        # ``store`` is the core Store (payees, rules, payouts); ``chat_store``
        # only holds the transcript. Keeping them separate means this module can
        # never write a money table.
        self.store = store
        self.chat = chat_store if chat_store is not None else ChatMessageStore(config.db)
        self.config = config
        self.desk = desk
        self._llm = llm
        self._model_config = model_config
        self._now = now

    # -------------------------------------------------------------- public API
    def handle(
        self,
        payer: str,
        message: str,
        conversation_id: str | None = None,
    ) -> ChatResult:
        text = str(message or "").strip()
        if not text:
            raise ChatError(VALIDATION, "message is required")
        if len(text) > MAX_MESSAGE_CHARS:
            raise ChatError(VALIDATION, "message is too long")

        cid = self._conversation_id(conversation_id)
        owner = self.chat.conversation_owner(cid)
        if owner is not None and owner != payer:
            # Same answer as an unknown id: never confirm another payer's id.
            raise ChatError(NOT_FOUND, "conversation not found", status=404)

        command = detect_command(text)
        if command is not None:
            reply = self._deterministic(command, payer)
            self._persist(cid, payer, text, reply, None, user_stored=False)
            return ChatResult(
                ok=True,
                conversation_id=cid,
                reply=reply,
                action=None,
                model=None,
            )

        if _HELP_RE.match(text):
            # A greeting or a capability question must never depend on the
            # model being up. Answer it from the same deterministic surface.
            reply = self._help_reply()
            self._persist(cid, payer, text, reply, None, user_stored=False)
            return ChatResult(
                ok=True,
                conversation_id=cid,
                reply=reply,
                action=None,
                model=None,
            )

        prior = self.chat.history(cid, payer, limit=HISTORY_LIMIT)
        self.chat.append(cid, payer, ROLE_USER, text, None)

        try:
            facts = self._facts(payer)
        except Exception:  # noqa: BLE001 - facts are advisory; the model card is not
            facts = fact_sheet(
                payer=payer, rate=None, rule=None, payees=[], receipts=[]
            )
        messages = build_messages(
            facts,
            [item.to_dict() for item in prior],
            text,
        )

        try:
            raw = self._model().complete(messages)
        except LLMError as exc:
            return self._model_failure(cid, payer, text, exc)
        except Exception as exc:  # noqa: BLE001 - never leak internals
            return self._model_failure(
                cid,
                payer,
                text,
                LLMError(CODE_MODEL_ERROR, "model request failed"),
                reason=type(exc).__name__,
            )

        model_name = getattr(self._model(), "model", None)
        try:
            reply, action = self._interpret(
                raw,
                payer=payer,
                message=text,
                payees=self._payee_dicts(payer),
                rule=self._rule_dict(payer),
            )
        except _ActionProblem as problem:
            reply = str(problem)
            action = None
            self._persist(cid, payer, text, reply, None, user_stored=True)
            return ChatResult(
                ok=True,
                conversation_id=cid,
                reply=reply,
                action=None,
                model=model_name,
            )
        except _ModelOutputError as problem:
            self._persist(
                cid, payer, text, _SAFE_FAILURE_REPLY, None, user_stored=True
            )
            return ChatResult(
                ok=False,
                conversation_id=cid,
                reply=_SAFE_FAILURE_REPLY,
                action=None,
                model=None,
                code=MODEL_UNAVAILABLE,
                message=f"model returned an unusable action: {problem}",
            )
        except Exception:  # noqa: BLE001 - an unexpected parser state fails closed
            self._persist(
                cid, payer, text, _SAFE_FAILURE_REPLY, None, user_stored=True
            )
            return ChatResult(
                ok=False,
                conversation_id=cid,
                reply=_SAFE_FAILURE_REPLY,
                action=None,
                model=None,
                code=MODEL_UNAVAILABLE,
                message="model output could not be validated",
            )

        self._persist(cid, payer, text, reply, action, user_stored=True)
        return ChatResult(
            ok=True,
            conversation_id=cid,
            reply=reply,
            action=action,
            model=model_name,
        )

    def history(
        self,
        payer: str,
        conversation_id: str,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        cid = str(conversation_id or "").strip()
        if not valid_conversation_id(cid):
            raise ChatError(VALIDATION, "invalid conversation_id")
        owner = self.chat.conversation_owner(cid)
        if owner is not None and owner != payer:
            return []
        return [
            item.to_dict()
            for item in self.chat.history(cid, payer, limit=max(1, int(limit)))
        ]

    # ------------------------------------------------------------- conversation
    def _conversation_id(self, value: str | None) -> str:
        if value is None or not str(value).strip():
            return new_conversation_id()
        cid = str(value).strip()
        if not valid_conversation_id(cid):
            raise ChatError(
                VALIDATION,
                "conversation_id must look like conv_<id>",
            )
        return cid

    def _persist(
        self,
        cid: str,
        payer: str,
        user_message: str,
        reply: str,
        action: dict[str, Any] | None,
        *,
        user_stored: bool,
    ) -> None:
        if not user_stored:
            self.chat.append(cid, payer, ROLE_USER, user_message, None)
        self.chat.append(cid, payer, ROLE_ASSISTANT, reply, action)

    # ---------------------------------------------------------- deterministic
    def _deterministic(self, command: str, payer: str) -> str:
        try:
            if command == "rate":
                return self._rate_reply()
            if command == "rules":
                return self._rules_reply(payer)
            if command == "payees":
                return self._payees_reply(payer)
            if command == "receipts":
                return self._receipts_reply(payer)
            return self._help_reply()
        except Exception:  # noqa: BLE001 - a known command still answers
            return _SAFE_FAILURE_REPLY

    def _rate_reply(self) -> str:
        try:
            state = get_desk_state(self.config, self.desk)
        except Exception:  # noqa: BLE001 - no invented rate
            return "The live rate is unavailable right now. No money moved."
        spread = int(state.spread_bps)
        out_micro = state.rate_micro * (10_000 - spread) // 10_000
        parts = [
            f"1 USDC = ₦{format_rate(state.rate_micro)}",
            f"you receive ₦{format_rate(out_micro)} after the {spread} bps spread",
        ]
        if state.paused:
            parts.append("the desk is paused, so quotes will wait")
        return " · ".join(parts) + "."

    def _rules_reply(self, payer: str) -> str:
        rule = self.store_rule(payer)
        if rule is None:
            return (
                "No payout rules are signed yet. Tell me a per-payout cap and a "
                'weekly cap (for example "cap 2 per payout, 10 per week") and '
                "I will draft the proposal to confirm in the app."
            )
        parts = [
            f"Per payout {format_usdc(rule.per_payout_cap_usdc)} USDC",
            f"per week {format_usdc(rule.weekly_cap_usdc)} USDC",
        ]
        if rule.min_rate_micro:
            parts.append(f"minimum rate ₦{format_rate(rule.min_rate_micro)}/USD")
        if rule.approval_threshold_usdc:
            parts.append(
                f"ask above {format_usdc(rule.approval_threshold_usdc)} USDC"
            )
        parts.append(f"allowlist {len(rule.payee_allowlist)} payees")
        if rule.expires_at:
            parts.append(f"expires at {rule.expires_at}")
        return "Your rules: " + ", ".join(parts) + f". Rule {rule.id} v{rule.version}."

    def _payees_reply(self, payer: str) -> str:
        payees = self.store.payees.list(payer)
        if not payees:
            return "No saved payees yet. Add one in the app before paying."
        lines = ["Saved payees:"]
        for payee in payees[:20]:
            wallet = str(payee.wallet)
            short = wallet if len(wallet) <= 12 else f"{wallet[:4]}...{wallet[-4:]}"
            allowed = "allowlisted" if payee.allowlisted else "not allowlisted"
            lines.append(f"- {payee.name} ({payee.id}) {short} — {allowed}")
        return "\n".join(lines)

    def _receipts_reply(self, payer: str) -> str:
        payouts = self.store.payouts.list(payer, limit=5)
        if not payouts:
            return "No payouts yet. Nothing has been sent from this wallet."
        names = {payee.id: payee.name for payee in self.store.payees.list(payer)}
        lines = ["Recent payouts:"]
        for payout in payouts:
            name = names.get(payout.payee_id, payout.payee_id)
            tail = ""
            if payout.txid:
                txid = str(payout.txid)
                tail = f", txid {txid[:6]}...{txid[-4:]}"
            lines.append(
                f"- {name}: {format_usdc(payout.amount_in_usdc)} USDC — "
                f"{payout.status.value}{tail} ({payout.created_at})"
            )
        return "\n".join(lines)

    def _help_reply(self) -> str:
        return (
            "I can answer rate, rules, payees and receipts, and draft one of: "
            "a quote/pay card for a saved payee, a rules proposal from numbers "
            "you state, or a pause/resume confirmation. I never move money or "
            "create a rule; you confirm in the app. Try: "
            '"pay Ada 0.1" or "cap 2 per payout, 10 per week".'
        )

    # -------------------------------------------------------------------- model
    def _model(self) -> Any:
        if self._llm is None:
            self._llm = ChatModel(self._model_config)
        return self._llm

    def _model_failure(
        self,
        cid: str,
        payer: str,
        user_message: str,
        exc: LLMError,
        *,
        reason: str | None = None,
    ) -> ChatResult:
        reply = _FALLBACK_REPLY
        # A known command never reaches here, but keep the fallback honest if
        # routing changes: answer it deterministically when possible.
        command = detect_command(user_message)
        if command is not None:
            reply = self._deterministic(command, payer)
        self._persist(cid, payer, user_message, reply, None, user_stored=True)
        return ChatResult(
            ok=False,
            conversation_id=cid,
            reply=reply,
            action=None,
            model=None,
            code=MODEL_UNAVAILABLE,
            message=(
                "the assistant is unavailable right now; no action was created"
                + (f" ({reason})" if reason else "")
            ),
        )

    def _interpret(
        self,
        raw: Any,
        *,
        payer: str,
        message: str,
        payees: Sequence[Mapping[str, Any]],
        rule: Mapping[str, Any] | None,
    ) -> tuple[str, dict[str, Any] | None]:
        if not isinstance(raw, Mapping):
            raise _ModelOutputError("output is not a JSON object")
        extra = set(raw) - {"reply", "action"}
        if extra:
            raise _ModelOutputError(f"unexpected top-level fields: {sorted(extra)}")
        if "reply" not in raw:
            raise _ModelOutputError("missing reply")
        reply = raw.get("reply")
        if not isinstance(reply, str) or not reply.strip():
            raise _ModelOutputError("reply must be a non-empty string")
        if len(reply) > MAX_REPLY_CHARS:
            raise _ModelOutputError("reply is too long")

        action_raw = raw.get("action")
        if action_raw is None:
            answer = reply.strip()
            if _CLAIM_RE.search(answer):
                # A chat reply must never claim a money movement or state change.
                return _SAFE_CLAIM_REPLY, None
            return answer, None
        if not isinstance(action_raw, Mapping):
            raise _ModelOutputError("action must be an object or null")

        kind = action_raw.get("type")
        if not isinstance(kind, str) or kind not in ACTION_TYPES:
            raise _ModelOutputError(f"unknown action type: {kind!r}")
        unknown = set(action_raw) - _MODEL_ACTION_FIELDS[kind]
        if unknown:
            raise _ModelOutputError(
                f"unexpected {kind} fields: {sorted(unknown)}"
            )

        if kind in {"quote", "pay"}:
            return self._quote_action(kind, action_raw, payer, message, payees, rule)
        if kind == "set_rules":
            return self._rules_action(action_raw, message)
        return self._toggle_action(kind)

    # -------------------------------------------------------------- quote / pay
    def _quote_action(
        self,
        kind: str,
        action: Mapping[str, Any],
        payer: str,
        message: str,
        payees: Sequence[Mapping[str, Any]],
        rule: Mapping[str, Any] | None,
    ) -> tuple[str, dict[str, Any] | None]:
        ref = action.get("payee_id")
        if not isinstance(ref, str) or not ref.strip():
            raise _ActionProblem(
                "Which saved payee should this go to? I can only pay a payee you "
                "already saved."
            )
        payee = _resolve_payee(payees, ref)
        if payee is None:
            raise _ActionProblem(
                f"I couldn't find a saved payee named {ref.strip()!r}. Add them "
                "in the app first; I won't send to a new address."
            )
        if not payee.get("allowlisted"):
            raise _ActionProblem(
                f"{payee.get('name')} is not allowlisted, so I can't draft that "
                "payout. Update the payee in the app first. No money moved."
            )
        if rule is not None and rule.get("payee_allowlist"):
            if str(payee.get("id")) not in {
                str(item) for item in rule.get("payee_allowlist") or []
            }:
                raise _ActionProblem(
                    f"{payee.get('name')} is not on your signed allowlist, so I "
                    "can't draft that payout. No money moved."
                )

        if "amount_usdc" not in action:
            raise _ActionProblem("How much USDC should I put on the card?")
        amount = _parse_usdc(action.get("amount_usdc"), field="amount_usdc")

        if rule is not None:
            try:
                check_caps(self.store, self.config, payer, amount, _rule_object(rule))
            except NairaError as exc:
                raise _ActionProblem(_cap_message(exc)) from None

        amount_text = format_usdc(amount)
        suffix = ""
        if rule is None:
            suffix = " You'll need to sign payout rules before confirming."
        elif rule.get("expires_at") and int(rule["expires_at"]) <= _now_epoch():
            suffix = " Your rules have expired; sign new ones before confirming."
        verb = "quote" if kind == "quote" else "payment"
        reply = (
            f"{payee.get('name')} — {amount_text} USDC is ready as a {verb} card."
            f"{suffix} Review and confirm in the app; nothing has moved."
        )
        return reply, {
            "type": kind,
            "payee_id": str(payee["id"]),
            "amount_usdc": amount_text,
            "expires_at": None,
        }

    # ------------------------------------------------------------------- rules
    def _rules_action(
        self, action: Mapping[str, Any], message: str
    ) -> tuple[str, dict[str, Any] | None]:
        per_raw = action.get("per_payout_cap_usdc")
        week_raw = action.get("weekly_cap_usdc")
        if per_raw is None and week_raw is None:
            raise _ActionProblem(
                "What caps should I propose? Tell me a per-payout cap and a "
                "weekly cap; I won't guess either one."
            )
        if per_raw is None:
            raise _ActionProblem(
                "What per-payout cap should I propose? I won't guess a cap."
            )
        if week_raw is None:
            raise _ActionProblem(
                "What weekly cap should I propose? I won't guess a cap."
            )

        per = _parse_usdc(per_raw, field="per_payout_cap_usdc")
        week = _parse_usdc(week_raw, field="weekly_cap_usdc")
        if not _number_stated(message, per):
            raise _ActionProblem(
                "That per-payout cap isn't a number you stated. Tell me the cap "
                "you want; I won't invent one."
            )
        if not _number_stated(message, week):
            raise _ActionProblem(
                "That weekly cap isn't a number you stated. Tell me the cap you "
                "want; I won't invent one."
            )
        if per > week:
            raise _ActionProblem(
                "The per-payout cap can't be above the weekly cap. Which numbers "
                "should I use?"
            )

        proposal: dict[str, Any] = {
            "type": "set_rules",
            "per_payout_cap_usdc": format_usdc(per),
            "weekly_cap_usdc": format_usdc(week),
            "expires_at": None,
        }
        summary = [
            f"{format_usdc(per)} USDC per payout",
            f"{format_usdc(week)} USDC per week",
        ]

        min_rate = action.get("min_rate_micro")
        if min_rate is not None:
            if isinstance(min_rate, bool) or not isinstance(min_rate, int):
                raise _ActionProblem(
                    "The minimum rate must be an integer in micro NGN per USD."
                )
            if min_rate < 0:
                raise _ActionProblem("The minimum rate can't be negative.")
            if not _rate_stated(message, min_rate):
                raise _ActionProblem(
                    "That minimum rate isn't a number you stated. Tell me the "
                    "rate you want; I won't invent one."
                )
            proposal["min_rate_micro"] = int(min_rate)
            summary.append(f"minimum rate ₦{format_rate(min_rate)}/USD")

        threshold = action.get("approval_threshold_usdc")
        if threshold is not None:
            value = _parse_usdc(threshold, field="approval_threshold_usdc")
            if not _number_stated(message, value):
                raise _ActionProblem(
                    "That approval threshold isn't a number you stated. Tell me "
                    "the amount you want; I won't invent one."
                )
            proposal["approval_threshold_usdc"] = format_usdc(value)
            summary.append(f"ask above {format_usdc(value)} USDC")

        reply = (
            "Proposed rules: "
            + ", ".join(summary)
            + ". Confirm in the app to sign; no rule has been created."
        )
        return reply, proposal

    # ---------------------------------------------------------------- pause/resume
    def _toggle_action(self, kind: str) -> tuple[str, dict[str, Any] | None]:
        if kind == "pause":
            reply = (
                "Pause is ready as a confirmation card. Nothing has changed yet; "
                "confirm in the app to pause scheduled payouts."
            )
        else:
            reply = (
                "Resume is ready as a confirmation card. Nothing has changed yet; "
                "confirm in the app to resume scheduled payouts."
            )
        return reply, {"type": kind, "expires_at": None}

    # --------------------------------------------------------------------- facts
    def _facts(self, payer: str) -> str:
        rule = self._rule_dict(payer)
        payees = self._payee_dicts(payer)
        receipts: list[dict[str, Any]] = []
        names = {payee["id"]: payee["name"] for payee in payees}
        try:
            for payout in self.store.payouts.list(payer, limit=5):
                receipts.append(
                    {
                        "payee_id": payout.payee_id,
                        "payee_name": names.get(payout.payee_id),
                        "amount_in_usdc": payout.amount_in_usdc,
                        "status": payout.status.value,
                        "created_at": payout.created_at,
                    }
                )
        except Exception:  # noqa: BLE001 - facts are advisory only
            receipts = []
        return fact_sheet(
            payer=payer,
            rate=self._rate_facts(),
            rule=rule,
            payees=payees,
            receipts=receipts,
        )

    def _rate_facts(self) -> dict[str, Any] | None:
        try:
            state = get_desk_state(self.config, self.desk)
        except Exception:  # noqa: BLE001 - prompt only; the quote is authoritative
            return None
        return {
            "rate_micro": state.rate_micro,
            "rate_out_micro": state.rate_micro * (10_000 - state.spread_bps) // 10_000,
            "spread_bps": state.spread_bps,
            "source": "desk",
            "paused": bool(state.paused),
        }

    def _rule_dict(self, payer: str) -> dict[str, Any] | None:
        rule = self.store_rule(payer)
        if rule is None:
            return None
        return {
            "id": rule.id,
            "version": rule.version,
            "per_payout_cap_usdc": rule.per_payout_cap_usdc,
            "weekly_cap_usdc": rule.weekly_cap_usdc,
            "min_rate_micro": rule.min_rate_micro,
            "approval_threshold_usdc": rule.approval_threshold_usdc,
            "payee_allowlist": list(rule.payee_allowlist),
            "expires_at": rule.expires_at,
        }

    def _payee_dicts(self, payer: str) -> list[dict[str, Any]]:
        return [
            {
                "id": payee.id,
                "name": payee.name,
                "wallet": payee.wallet,
                "allowlisted": bool(payee.allowlisted),
            }
            for payee in self.store.payees.list(payer)
        ]

    def store_rule(self, payer: str):
        try:
            return self.store.rules.latest(payer)
        except Exception:  # noqa: BLE001 - a missing rule is a normal state
            return None

    def _now_epoch(self) -> int:
        if self._now is not None:
            return int(self._now)
        from ..core.timeutil import now_epoch

        return int(now_epoch())


_SAFE_FAILURE_REPLY = (
    "I couldn't turn that into a safe action, so nothing was created and no "
    "money moved. Try naming a saved payee and an amount, or ask for rate, "
    "rules, payees, receipts or help."
)

_SAFE_CLAIM_REPLY = (
    "I can't send money or change your rules from chat. I can draft a card for "
    "you to confirm in the app; nothing has moved."
)

_FALLBACK_REPLY = (
    "The assistant is unavailable right now, so I didn't create or change "
    "anything. You can still ask for rate, rules, payees, receipts or help; "
    "payments are confirmed in the app."
)


# ------------------------------------------------------------------- helpers
def detect_command(message: str) -> str | None:
    """Recognise a deterministic command, including ``what's the rate``.

    Only the first meaningful word is considered, so a sentence that merely
    mentions a command later ("pay Ada and check the rate") still goes to the
    model for a single, validated action.
    """

    text = str(message or "").strip()
    for _ in range(4):
        stripped = _LEAD_RE.sub("", text, count=1)
        stripped = _FILLER_RE.sub("", stripped, count=1)
        if stripped == text:
            break
        text = stripped
    match = _COMMAND_RE.match(text)
    if not match:
        return None
    token = match.group(1).lower()
    return token if token in COMMANDS else None


def _parse_usdc(value: Any, *, field: str) -> int:
    if isinstance(value, bool) or value is None:
        raise _ActionProblem(f"{field} must be a positive decimal amount.")
    if isinstance(value, float):
        raw = str(value)
    elif isinstance(value, (int, str)):
        raw = str(value).strip()
    elif isinstance(value, Decimal):
        raw = str(value)
    else:
        raise _ActionProblem(f"{field} must be a positive decimal amount.")
    if not raw:
        raise _ActionProblem(f"{field} must be a positive decimal amount.")
    try:
        decimal_value = Decimal(raw)
    except InvalidOperation:
        raise _ActionProblem(
            f"{field} must be a positive decimal amount, not {raw!r}."
        ) from None
    if not decimal_value.is_finite() or decimal_value <= 0:
        raise _ActionProblem(f"{field} must be greater than zero.")
    scaled = decimal_value * MICRO
    if scaled != scaled.to_integral_value():
        raise _ActionProblem(f"{field} can have at most six decimals.")
    amount = int(scaled)
    if amount <= 0:
        raise _ActionProblem(f"{field} rounds to zero.")
    return amount


def _resolve_payee(
    payees: Sequence[Mapping[str, Any]], ref: str
) -> Mapping[str, Any] | None:
    wanted = str(ref).strip()
    lowered = wanted.casefold()
    for payee in payees:
        if str(payee.get("id")) == wanted:
            return payee
    matches = [
        payee for payee in payees if str(payee.get("name") or "").casefold() == lowered
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        return None
    matches = [
        payee
        for payee in payees
        if str(payee.get("name") or "").casefold().startswith(lowered)
    ]
    return matches[0] if len(matches) == 1 else None


def _number_stated(message: str, amount: int) -> bool:
    """True when ``amount`` base units appears as a number in the message."""

    target = Decimal(int(amount)) / MICRO
    for token in re.findall(r"\d[\d,]*(?:\.\d+)?", message):
        try:
            if Decimal(token.replace(",", "")) == target:
                return True
        except InvalidOperation:
            continue
    return False


def _rate_stated(message: str, rate_micro: int) -> bool:
    value = Decimal(int(rate_micro))
    micro = value / MICRO
    for token in re.findall(r"\d[\d,]*(?:\.\d+)?", message):
        try:
            number = Decimal(token.replace(",", ""))
        except InvalidOperation:
            continue
        if number == value or number == micro:
            return True
    return False


def _rule_object(rule: Mapping[str, Any]):
    """A tiny object with the attributes ``api.services.check_caps`` reads."""

    class _Rule:
        per_payout_cap_usdc = int(rule.get("per_payout_cap_usdc") or 0)
        weekly_cap_usdc = int(rule.get("weekly_cap_usdc") or 0)
        min_rate_micro = int(rule.get("min_rate_micro") or 0)
        approval_threshold_usdc = int(rule.get("approval_threshold_usdc") or 0)
        payee_allowlist = list(rule.get("payee_allowlist") or [])
        id = rule.get("id")
        version = rule.get("version")

    return _Rule()


def _cap_message(exc: NairaError) -> str:
    detail = exc.detail if isinstance(exc.detail, Mapping) else {}
    if detail.get("cap_type") == "per_payout":
        return (
            f"That's above your per-payout cap of "
            f"{format_usdc(int(detail.get('cap_usdc') or 0))} USDC. "
            "Nothing moved; change the amount or your rules."
        )
    if detail.get("cap_type") == "weekly":
        return (
            f"That would go above your weekly cap of "
            f"{format_usdc(int(detail.get('cap_usdc') or 0))} USDC. "
            "Nothing moved; change the amount or your rules."
        )
    return f"{exc.message}. Nothing moved."


__all__ = [
    "ChatError",
    "ChatModel",
    "ChatResult",
    "ChatService",
    "COMMANDS",
    "MODEL_UNAVAILABLE",
    "detect_command",
]

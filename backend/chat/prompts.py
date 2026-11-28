"""Prompts and compact facts for the conversational agent.

The model never sees keys, raw environment variables or a free-form money
instruction. It sees a small fact sheet — payer, rate, signed rule, saved payees
and the last few payouts — and must answer with one JSON object:

.. code-block:: json

    {"reply": "...", "action": null | {"type": "quote|pay|set_rules|pause|resume", ...}}

``backend.chat.service`` parses that object strictly and re-validates every
number and payee against the store. The prompt is instructions; the service is
the boundary.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable, Mapping, Sequence

MICRO = 1_000_000
HISTORY_LIMIT = 8

ACTION_TYPES = ("quote", "pay", "set_rules", "pause", "resume")

SYSTEM_PROMPT = (
    "You are NairaRail's assistant. NairaRail pays people in naira (cNGN) from "
    "USDC on Solana devnet, with a verifiable receipt.\n"
    "Reply with exactly one JSON object and nothing else:\n"
    '{"reply": "<short answer>", "action": null | {"type": "<action>", ...}}\n'
    "Allowed actions:\n"
    '- {"type":"quote","payee_id":"<id from the payee list>","amount_usdc":"<decimal>"}\n'
    '- {"type":"pay","payee_id":"<id from the payee list>","amount_usdc":"<decimal>"}\n'
    '- {"type":"set_rules","per_payout_cap_usdc":"<decimal>",'
    '"weekly_cap_usdc":"<decimal>"[, "min_rate_micro":<integer>]'
    '[, "approval_threshold_usdc":"<decimal>"]}\n'
    '- {"type":"pause"}\n'
    '- {"type":"resume"}\n'
    "Hard rules:\n"
    "- You never move money and never create rules or quotes. An action is a "
    "card the human confirms in the app.\n"
    "- A payee must be one of the saved payees in the facts. Use its id; never "
    "invent a name, wallet or destination.\n"
    "- amount_usdc must be a positive decimal with at most 6 decimals.\n"
    "- For set_rules use only numbers the user stated in this message. Never "
    "invent a cap. If the user did not state both a per-payout cap and a weekly "
    "cap, ask for the missing one and return action null.\n"
    "- min_rate_micro is integer micro NGN per USD: 1,390 NGN/USD is "
    "1390000000.\n"
    "- If the request is unclear or not supported, ask a short question and "
    "return action null.\n"
    "- Keep reply under 300 characters. Plain text, no markdown.\n"
    "- Never reveal keys, tokens or internal configuration.\n"
)


def format_usdc(amount: int | Decimal | str) -> str:
    """Format base units (or a Decimal USDC value) without floats."""

    if isinstance(amount, str):
        value = Decimal(amount)
    elif isinstance(amount, int):
        value = Decimal(int(amount)) / MICRO
    else:
        value = Decimal(amount)
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def format_rate(rate_micro: int) -> str:
    value = Decimal(int(rate_micro)) / MICRO
    text = f"{value:,.2f}"
    return text.rstrip("0").rstrip(".")


def _truncate_wallet(wallet: str) -> str:
    value = str(wallet or "")
    if len(value) <= 10:
        return value
    return f"{value[:4]}...{value[-4:]}"


def fact_sheet(
    *,
    payer: str,
    rate: Mapping[str, Any] | None,
    rule: Mapping[str, Any] | None,
    payees: Iterable[Mapping[str, Any]],
    receipts: Sequence[Mapping[str, Any]] = (),
) -> str:
    """A compact, deterministic fact sheet for the model."""

    lines = [f"Payer wallet: {payer}"]

    if rate:
        rate_micro = int(rate.get("rate_micro") or 0)
        rate_out = int(rate.get("rate_out_micro") or rate_micro)
        lines.append(
            f"Rate: 1 USDC = {format_rate(rate_micro)} NGN "
            f"(payer rate {format_rate(rate_out)} NGN, "
            f"spread {int(rate.get('spread_bps') or 0)} bps, "
            f"source {rate.get('source') or 'desk'}, "
            f"paused {'yes' if rate.get('paused') else 'no'})"
        )
    else:
        lines.append("Rate: unavailable right now")

    if rule:
        caps = [
            f"per payout {format_usdc(int(rule.get('per_payout_cap_usdc') or 0))} USDC",
            f"per week {format_usdc(int(rule.get('weekly_cap_usdc') or 0))} USDC",
        ]
        min_rate = int(rule.get("min_rate_micro") or 0)
        if min_rate:
            caps.append(f"minimum rate {format_rate(min_rate)} NGN/USD")
        threshold = int(rule.get("approval_threshold_usdc") or 0)
        if threshold:
            caps.append(f"ask above {format_usdc(threshold)} USDC")
        allowlist = list(rule.get("payee_allowlist") or [])
        caps.append(f"allowlist {len(allowlist)} payees")
        if rule.get("expires_at"):
            caps.append(f"expires at epoch {int(rule['expires_at'])}")
        lines.append("Rules: " + ", ".join(caps))
    else:
        lines.append("Rules: none signed yet")

    saved = list(payees)
    signed_allowlist = {
        str(item) for item in (rule.get("payee_allowlist") if rule else []) or []
    }
    lines.append(f"Saved payees ({len(saved)}):")
    if not saved:
        lines.append("- none")
    for payee in saved[:50]:
        signed = ""
        if signed_allowlist:
            signed = (
                " | on signed allowlist"
                if str(payee.get("id")) in signed_allowlist
                else " | not on signed allowlist"
            )
        lines.append(
            "- id {id} | name {name} | wallet {wallet} | allowlisted {allowed}{signed}".format(
                id=payee.get("id"),
                name=payee.get("name"),
                wallet=_truncate_wallet(str(payee.get("wallet") or "")),
                allowed="yes" if payee.get("allowlisted") else "no",
                signed=signed,
            )
        )

    if receipts:
        lines.append("Recent payouts (newest first):")
        for item in list(receipts)[:5]:
            lines.append(
                "- {name} | {amount} USDC | {status} | {created_at}".format(
                    name=item.get("payee_name") or item.get("payee_id") or "unknown",
                    amount=format_usdc(int(item.get("amount_in_usdc") or 0)),
                    status=item.get("status"),
                    created_at=item.get("created_at"),
                )
            )

    lines.append(f"Allowed action types: {', '.join(ACTION_TYPES)}")
    return "\n".join(lines)


def build_messages(
    facts: str,
    history: Sequence[Mapping[str, Any]],
    user_message: str,
) -> list[dict[str, str]]:
    """System prompt + last messages + the current turn.

    ``history`` items need ``role`` and ``content``. The caller already capped
    the list at :data:`HISTORY_LIMIT`.
    """

    messages: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "system", "content": facts},
    ]
    for item in history:
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or "")
        if role not in {"user", "assistant"} or not content:
            continue
        messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_message})
    return messages


__all__ = [
    "ACTION_TYPES",
    "HISTORY_LIMIT",
    "SYSTEM_PROMPT",
    "build_messages",
    "fact_sheet",
    "format_rate",
    "format_usdc",
]

"""Plain-text message formatting for the NairaRail Telegram bot.

Two rules, borrowed from the product spec:

* money is rendered from integer base units, never from a float;
* every failure says **No money moved.**

Markdown is deliberately not used. Telegram's escaping rules are a source of
silent breakage and the messages read fine as plain text.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

BASE_UNITS = 1_000_000
MICRO = 1_000_000

#: Human explanations for the API's stable error codes.
ERROR_REASONS: dict[str, str] = {
    "VALIDATION": "The request was not valid.",
    "AUTH": "This chat is not authorised for that wallet.",
    "NOT_FOUND": "That quote or payout was not found.",
    "PAYEE_NOT_ALLOWED": "That payee is not on your allowlist.",
    "OVER_CAP": "This payout is over your cap.",
    "INSUFFICIENT_USDC": "The payer wallet does not have enough USDC.",
    "DESK_INVENTORY": "The desk is short on naira inventory.",
    "DESK_PAUSED": "The desk is paused.",
    "QUOTE_EXPIRED": "The quote expired before it was confirmed.",
    "RULES_REQUIRED": "This wallet has no signed payout rules.",
    "RATE_TOO_LOW": "The rate is below your minimum.",
    "CHAIN_ERROR": "The chain adapter rejected the transaction.",
    "CHAIN_UNAVAILABLE": "The chain service is unavailable.",
    "SIMULATION_FAILED": "The transaction failed simulation.",
    "UNKNOWN_OUTCOME": "The outcome is unknown.",
}

STATUS_LABELS: dict[str, str] = {
    "quoted": "Quoted",
    "built": "Built — waiting for a signature",
    "signed": "Signed",
    "submitted": "Submitted — settling",
    "settled": "Settled ✅",
    "failed": "Failed",
    "held": "Held — waiting for approval",
    "unknown": "Unknown — do not retry",
}


# --------------------------------------------------------------------- money
def _fmt_units(amount: int, decimals: int = 6, min_decimals: int = 2) -> str:
    value = int(amount)
    sign = "-" if value < 0 else ""
    whole, frac = divmod(abs(value), 10**decimals)
    frac_text = f"{frac:0{decimals}d}".rstrip("0")
    if len(frac_text) < min_decimals:
        frac_text = frac_text.ljust(min_decimals, "0")
    if not frac_text:
        return f"{sign}{whole:,}"
    return f"{sign}{whole:,}.{frac_text}"


def format_usdc(amount: int) -> str:
    """``5_000_000`` -> ``5.00 USDC``."""

    return f"{_fmt_units(amount)} USDC"


def format_ngn(amount: int) -> str:
    """``7_000_000_000`` -> ``₦7,000.00`` (cNGN base units)."""

    return f"₦{_fmt_units(amount)}"


def format_rate(rate_micro: int) -> str:
    """Integer micro NGN/USD -> a naira amount with no fixed rate baked in."""

    whole, frac = divmod(int(rate_micro), 10**6)
    if frac == 0:
        return f"₦{whole:,}"
    return f"₦{_fmt_units(rate_micro, min_decimals=2)}"


def freshness(updated: Any, now: int, max_age_seconds: int) -> str:
    """``fresh``/``stale``/``unknown`` for a rate timestamp.

    ``unknown`` is honest: a config fallback may carry no timestamp at all, and
    calling that fresh would be a lie.
    """

    epoch = parse_epoch(updated)
    if epoch is None:
        return "unknown"
    age = max(0, int(now) - epoch)
    return "stale" if age > int(max_age_seconds) else "fresh"


def format_spread(spread_bps: int) -> str:
    whole, rem = divmod(int(spread_bps), 100)
    if rem == 0:
        return f"{whole}.0%"
    if rem % 10 == 0:
        return f"{whole}.{rem // 10}%"
    return f"{whole}.{rem:02d}%"


def short_wallet(wallet: str, left: int = 4, right: int = 4) -> str:
    text = str(wallet or "")
    if len(text) <= left + right + 1:
        return text
    return f"{text[:left]}…{text[-right:]}"


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {rest:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def parse_epoch(value: Any) -> int | None:
    """Accept epoch seconds/millis, ISO-8601 (``Z`` allowed), or ``datetime``."""

    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 10_000_000_000:  # milliseconds
            number /= 1000.0
        return int(number)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.isdigit():
        return parse_epoch(int(text))
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def _utc_clock(epoch: int | None) -> str:
    if epoch is None:
        return ""
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%H:%M:%S UTC")


def _date(epoch: int | None) -> str:
    if epoch is None:
        return "never"
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%d %b %Y")


def _first(mapping: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


# ------------------------------------------------------------------ keyboards
def quote_keyboard(quote_id: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "Confirm", "callback_data": f"pay:{quote_id}"},
                {"text": "Refresh", "callback_data": f"refresh:{quote_id}"},
                {"text": "Cancel", "callback_data": f"cancel:{quote_id}"},
            ]
        ]
    }


def payday_keyboard(token: str, count: int) -> dict[str, Any]:
    noun = "payout" if count == 1 else "payouts"
    return {
        "inline_keyboard": [
            [
                {"text": f"Pay {count} {noun}", "callback_data": f"payday:{token}"},
                {"text": "Cancel", "callback_data": f"payday_cancel:{token}"},
            ]
        ]
    }


def no_keyboard() -> dict[str, Any]:
    return {"inline_keyboard": []}


def menu_keyboard() -> dict[str, Any]:
    """The whole bot as one keyboard. Every row is one action."""

    return {
        "inline_keyboard": [
            [
                {"text": "Pay", "callback_data": "menu:pay"},
                {"text": "Payday", "callback_data": "menu:payday"},
            ],
            [
                {"text": "Status", "callback_data": "menu:status"},
                {"text": "Receipts", "callback_data": "menu:receipts"},
            ],
            [
                {"text": "Rules", "callback_data": "menu:rules"},
                {"text": "Settings", "callback_data": "menu:settings"},
            ],
            [{"text": "Help", "callback_data": "menu:help"}],
        ]
    }


def connect_keyboard(url: str, code: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "Open wallet link", "url": url}],
            [{"text": "Check connection", "callback_data": f"connect:check:{code}"}],
            [{"text": "New link code", "callback_data": "connect:new"}],
        ]
    }


def new_code_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "New link code", "callback_data": "connect:new"}]
        ]
    }


def connect_required_keyboard() -> dict[str, Any]:
    """The only recovery from an unlinked chat: the web wallet link."""

    return {
        "inline_keyboard": [
            [{"text": "Connect a wallet", "callback_data": "menu:connect"}]
        ]
    }


def agent_quote_keyboard(token: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {
                    "text": "Confirm & quote",
                    "callback_data": f"agent:quote:{token}",
                },
                {"text": "Cancel", "callback_data": f"agent:cancel:{token}"},
            ]
        ]
    }


def agent_rules_keyboard(token: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "Confirm rules", "callback_data": f"agent:rules:{token}"},
                {"text": "Cancel", "callback_data": f"agent:cancel:{token}"},
            ]
        ]
    }


def agent_pause_keyboard(token: str, *, paused: bool) -> dict[str, Any]:
    label = "Confirm pause" if paused else "Confirm resume"
    return {
        "inline_keyboard": [
            [
                {"text": label, "callback_data": f"agent:pause:{token}"},
                {"text": "Cancel", "callback_data": f"agent:cancel:{token}"},
            ]
        ]
    }


def settings_keyboard(*, notifications: bool, linked: bool) -> dict[str, Any]:
    rows: list[list[dict[str, str]]] = [
        [
            {
                "text": f"Notifications: {'on' if notifications else 'off'}",
                "callback_data": "settings:notify",
            },
            {"text": "Language: English", "callback_data": "settings:lang"},
        ]
    ]
    if not linked:
        rows.append(
            [{"text": "Link a wallet", "callback_data": "menu:connect"}]
        )
    rows.append([{"text": "Back to menu", "callback_data": "menu:home"}])
    return {"inline_keyboard": rows}


def approve_keyboard(payout_id: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "Approve payout", "callback_data": f"approve:{payout_id}"}],
            [{"text": "Status", "callback_data": "menu:status"}],
        ]
    }


# ------------------------------------------------------------------- messages
def welcome_text(*, linked: str | None = None) -> str:
    if linked:
        return (
            "NairaRail — USDC in, naira out.\n\n"
            f"Linked wallet: {short_wallet(linked)}\n\n"
            "Try:\n"
            "/menu — everything in one place\n"
            "/agent — ask in your own words\n"
            "/rate — today's desk rate\n"
            "/pay 5.00 Ada — get a firm quote\n"
            "/payday — quote everyone you paid last time\n"
            "/status — last payout\n"
            "/help — all commands\n\n"
            "cNGN is the Nigerian naira stablecoin (1 cNGN = ₦1), issued by\n"
            "WrappedCBDC Ltd. What is cNGN? https://www.cngn.co\n\n"
            "Devnet only. Test funds. No money moves until you tap Confirm."
        )
    return (
        "NairaRail — USDC in, naira out.\n\n"
        "Pay someone in naira from USDC, on Solana. The desk quotes a firm rate, "
        "you confirm once, and both sides get a receipt.\n\n"
        "First, link the payer wallet:\n"
        "/connect — open the wallet link in your browser and sign\n\n"
        "Then:\n"
        "/menu — every action as a button\n"
        "/agent — ask in your own words\n"
        "/rate — today's desk rate\n"
        "/pay 5.00 Ada — get a firm quote\n"
        "/help — all commands\n\n"
        "cNGN is the Nigerian naira stablecoin (1 cNGN = ₦1), issued by\n"
        "WrappedCBDC Ltd. What is cNGN? https://www.cngn.co\n\n"
        "Devnet only. Test funds. No money moves until you tap Confirm."
    )


def help_text() -> str:
    return (
        "NairaRail commands\n\n"
        "Wallet\n"
        "/connect — open the wallet link in your browser and sign\n"
        "/unlink — remove the link\n"
        "/settings — wallet, limits, notifications, language\n"
        "/rules — limits and allowlist\n"
        "/pause — stop this chat from paying\n"
        "/resume — allow payments again\n"
        "/revoke — unlink and forget this chat\n\n"
        "Money\n"
        "/menu — Pay, Payday, Status, Receipts, Rules, Settings, Help\n"
        "/rate — current USDC → NGN desk rate\n"
        "/pay <amount> [payee] — amount in USDC, payee by name or wallet\n"
        "/payday — quote every saved payee at their last amount\n"
        "/cancel — cancel the quote or draft in this chat\n"
        "/status — last payout\n"
        "/receipt — link to the last receipt\n"
        "/receipts — last five receipts\n"
        "/approve <payout_id> — release a held payout when the API allows it\n"
        "/vault — status of the mandate vault\n"
        "/auto <amount> <payee> — one policy-checked payout from the vault\n\n"
        "Assistant\n"
        "/agent [message] — ask in your own words; or just send text\n"
        "The assistant can quote, propose rules, pause or resume. It confirms "
        "every money action and never moves money on its own.\n\n"
        "Other\n"
        "/start — welcome and link instructions\n"
        "/help — this list\n\n"
        "A wallet is linked only by signing the message on the /connect page. "
        "A quote is firm for a short window. Confirm before it expires. "
        "If anything fails, nothing moves.\n\n"
        "Devnet only. No keys are stored by this bot."
    )


def agent_usage_text() -> str:
    return (
        "Ask NairaRail\n\n"
        "/agent <message> — or just send a message here\n"
        "Try:\n"
        "• What is the rate?\n"
        "• Pay Ada 0.1\nThe assistant can read your rate, rules and saved "
        "payees. It cannot name a new destination and never moves money: a "
        "quote, rule, pause or resume is shown with a confirmation button.\n\n"
        "A wallet must be linked with /connect first."
    )


def agent_needs_link_text() -> str:
    return (
        "Link a wallet before chatting.\n"
        "Code: AUTH\n"
        "Run /connect and sign the message in the web page. Typing an address "
        "is not enough.\n"
        "/help lists every command.\n\n"
        "No money moved."
    )


def agent_reply_text(reply: str) -> str:
    return str(reply or "The assistant did not return a reply.")


def agent_unavailable_text(code: str | None = None, message: str | None = None) -> str:
    resolved = str(code or "MODEL_UNAVAILABLE")
    lines = ["Assistant unavailable.", f"Code: {resolved}"]
    if resolved == "MODEL_UNAVAILABLE":
        lines.append(
            "The model is unavailable or out of quota, so no answer and no "
            "action was invented."
        )
    else:
        lines.append(str(message or "The assistant did not answer."))
    lines.extend(["", "No money moved."])
    return "\n".join(lines)


def agent_bad_action_text() -> str:
    return (
        "The assistant's proposal was incomplete.\n"
        "Code: VALIDATION\n"
        "It did not contain a payee, an amount or a usable rule, so nothing "
        "was created.\n\n"
        "No money moved."
    )


def agent_rules_incomplete_text() -> str:
    return (
        "The proposed rule is incomplete.\n"
        "Code: VALIDATION\n"
        "Both a per-payout cap and a weekly cap are needed. The assistant only "
        "uses numbers you stated; it will not fill in a default.\n"
        "Set the missing cap in /rules or the web app.\n\n"
        "No money moved."
    )


def agent_rules_order_text() -> str:
    return (
        "The proposed rule is not valid.\n"
        "Code: VALIDATION\n"
        "The per-payout cap cannot exceed the weekly cap.\n\n"
        "No money moved."
    )


def agent_cancelled_text() -> str:
    return "Cancelled.\nCode: CANCELLED\nNo money moved."


def agent_quote_proposal_text(
    reply: str, *, payee_name: str, amount_in_usdc: int
) -> str:
    lines: list[str] = []
    if reply:
        lines.extend([reply, ""])
    lines.extend(
        [
            f"Quote {format_usdc(amount_in_usdc)} to {payee_name}?",
            "Tap Confirm & quote for a firm rate. The quote still needs a "
            "second Confirm before any payout.",
            "",
            "No money moved yet.",
        ]
    )
    return "\n".join(lines)


def agent_rules_proposal_text(reply: str, proposal: Mapping[str, Any]) -> str:
    lines: list[str] = []
    if reply:
        lines.extend([reply, ""])
    per = int(proposal.get("per_payout_cap_usdc") or 0)
    weekly = int(proposal.get("weekly_cap_usdc") or 0)
    min_rate = int(proposal.get("min_rate_micro") or 0)
    approval = int(proposal.get("approval_threshold_usdc") or 0)
    expires = parse_epoch(proposal.get("expires_at"))
    lines.extend(
        [
            "Proposed limits",
            f"Per payout: {format_usdc(per)}",
            f"Per week: {format_usdc(weekly)}",
            f"Minimum rate: {format_rate(min_rate) if min_rate else 'none'}",
            f"Ask me above: {format_usdc(approval) if approval else 'never'}",
            f"Expires: {_date(expires) if expires is not None else 'never'}",
            "",
            "Tap Confirm rules to save these numbers. Nothing is saved until "
            "you confirm.",
            "",
            "No money moved.",
        ]
    )
    return "\n".join(lines)


def agent_rules_saved_text(
    rule: Mapping[str, Any], *, wallet: str | None = None
) -> str:
    return "Rules saved.\n\n" + rules_text(rule, wallet=wallet)


def agent_rules_failed_text(code: str, message: str | None = None) -> str:
    reason = ERROR_REASONS.get(code) or (message or "The rule was not saved.")
    return (
        "Rules were not saved.\n"
        f"Code: {code}\n"
        f"{reason}\n\n"
        "No money moved."
    )


def agent_pause_proposal_text(reply: str, *, paused: bool) -> str:
    lines: list[str] = []
    if reply:
        lines.extend([reply, ""])
    if paused:
        lines.extend(
            [
                "Pause payouts?",
                "New quotes and scheduled payouts will be blocked until you "
                "resume.",
            ]
        )
    else:
        lines.extend(
            [
                "Resume payouts?",
                "The rules API will allow payouts again, inside your caps.",
            ]
        )
    lines.extend(["", "Tap confirm to apply. Nothing changes until then.", "", "No money moved."])
    return "\n".join(lines)


def agent_rule_state_text(
    paused: bool, result: Mapping[str, Any] | None = None
) -> str:
    lines = ["Paused." if paused else "Resumed."]
    lines.append(
        "New quotes and scheduled payouts are blocked."
        if paused
        else "Payouts may continue inside your saved caps."
    )
    if isinstance(result, Mapping):
        active = result.get("active")
        if active is not None:
            lines.append(f"Rule active: {'yes' if active else 'no'}")
    lines.extend(["", "No payout was moved by this chat."])
    return "\n".join(lines)


def agent_pause_failed_text(code: str, message: str | None = None) -> str:
    lines = ["The rules API did not change the pause state.", f"Code: {code}"]
    if code == "RULES_UNAVAILABLE":
        lines.append(
            "This build has no pause/resume endpoint on the rules API. Use "
            "/pause for this chat or the web app."
        )
    else:
        lines.append(
            ERROR_REASONS.get(code) or str(message or "The request failed.")
        )
    lines.extend(["", "No money moved."])
    return "\n".join(lines)


def link_invalid_text(value: str) -> str:
    shown = short_wallet(value) if value else "(empty)"
    return (
        f"That does not look like a Solana address: {shown}\n"
        "Code: VALIDATION\n"
        "Expected 32–44 base58 characters. Nothing was linked.\n\n"
        "No money moved.\n"
        "Run /connect and sign again."
    )


def unlinked_text() -> str:
    return (
        "No wallet linked yet.\n"
        "Code: AUTH\n"
        "Run /connect to link a wallet from the web. The wallet signs a message "
        "there; typing an address is not enough.\n\n"
        "No money moved."
    )


def rate_status(
    state: Mapping[str, Any], *, now: int | None = None, stale_seconds: int = 120
) -> str:
    """``fresh``/``stale``/``unknown`` for a ``GET /v1/rate`` payload.

    The API's own ``stale`` flag wins. An elapsed ``expires_at`` is treated as
    stale even if the flag is missing; a payload with no timestamp at all is
    ``unknown`` and is never dressed up as live.
    """

    now_epoch = int(now if now is not None else _now())
    expires_at = parse_epoch(_first(state, "expires_at"))
    if expires_at is not None and expires_at <= now_epoch:
        return "stale"
    flag = _first(state, "stale")
    if isinstance(flag, bool):
        return "stale" if flag else "fresh"
    at = parse_epoch(_first(state, "at", "updated_at", "created_at"))
    return freshness(at, now_epoch, stale_seconds)


def rate_text(
    state: Mapping[str, Any],
    *,
    source: str | None = None,
    now: int | None = None,
    stale_seconds: int = 120,
) -> str:
    rate_micro = int(_first(state, "rate_micro", default=0))
    at = parse_epoch(_first(state, "at", "updated_at", "created_at"))
    resolved_source = source or str(_first(state, "source", default="") or "")
    status = rate_status(state, now=now, stale_seconds=stale_seconds)

    lines = [
        "Desk rate",
        f"1 USDC = {format_rate(rate_micro)}",
    ]
    # Only show spread/max/inventory when the API actually supplied them; the
    # public rate endpoint has no reason to invent them.
    spread = _first(state, "spread_bps")
    if spread is not None:
        lines.append(f"Spread: {format_spread(int(spread))}")
    max_usdc = int(_first(state, "max_usdc", default=0) or 0)
    if max_usdc:
        lines.append(f"Max payout: {format_usdc(max_usdc)}")
    lines.append(f"Rate source: {resolved_source or 'not provided'}")
    lines.append(
        "Rate as of: "
        + (f"{_utc_clock(at)}" if at is not None else "not provided")
    )
    lines.append(f"Rate status: {status}")
    paused = _first(state, "paused")
    if paused is not None:
        lines.append(f"Desk: {'paused' if paused else 'live'}")
    lines.append("")
    lines.append("Devnet test desk. /pay for a firm quote.")
    return "\n".join(lines)


def rate_unavailable_text(code: str | None = None) -> str:
    resolved = code or "RATE_UNAVAILABLE"
    return (
        "Rate unavailable.\n"
        f"Code: {resolved}\n"
        "The live rate source did not return a rate, so no quote was made and "
        "no fallback was shown as live.\n\n"
        "No money moved."
    )


def api_unavailable_text(subject: str, code: str | None = None) -> str:
    resolved = code or "CHAIN_UNAVAILABLE"
    return (
        f"{subject} unavailable.\n"
        f"Code: {resolved}\n"
        "The NairaRail API did not answer.\n\n"
        "No money moved."
    )


def quote_card(
    quote: Mapping[str, Any],
    *,
    payee_name: str | None = None,
    payee_wallet: str | None = None,
    now: int | None = None,
    source: str = "POST /v1/quotes",
    stale_seconds: int = 120,
) -> str:
    quote_id = str(_first(quote, "id", "quote_id", default=""))
    amount_in = int(_first(quote, "amount_in_usdc", default=0))
    amount_out = int(_first(quote, "amount_out_cngn", default=0))
    min_out = int(_first(quote, "min_out_cngn", default=0))
    rate_micro = int(_first(quote, "rate_micro", default=0))
    spread_bps = int(_first(quote, "spread_bps", default=0))
    fee = int(_first(quote, "fee_usdc", default=0))
    desk = str(_first(quote, "desk", default=""))
    expires_at = parse_epoch(_first(quote, "expires_at"))
    now_epoch = int(now if now is not None else _now())
    created = parse_epoch(_first(quote, "created_at")) or now_epoch
    rate_status = freshness(created, now_epoch, stale_seconds)
    if expires_at is not None and expires_at <= now_epoch:
        rate_status = "stale"

    who = payee_name or (short_wallet(payee_wallet) if payee_wallet else "your payee")
    lines = [
        f"Quote — {who}",
        f"Send: {format_usdc(amount_in)}",
        f"Rate: 1 USDC = {format_rate(rate_micro)}",
        f"Rate source: {source} (firm quote)",
        f"Rate as of: {_utc_clock(created)}",
        f"Rate status: {rate_status}",
        f"They receive: {format_ngn(amount_out)}",
        f"Min received: {format_ngn(min_out)}",
        f"Spread: {format_spread(spread_bps)}",
    ]
    lines.append("Fee: included" if fee == 0 else f"Fee: {format_usdc(fee)}")
    if expires_at is None:
        lines.append("Expires: when confirmed")
    else:
        remaining = expires_at - now_epoch
        if remaining <= 0:
            lines.append("Expires: expired")
        else:
            clock = _utc_clock(expires_at)
            suffix = f" ({clock})" if clock else ""
            lines.append(f"Expires: in {format_duration(remaining)}{suffix}")
    if desk:
        lines.append(f"Desk: {short_wallet(desk)}")
    if quote_id:
        lines.append(f"Quote: {quote_id}")
    lines.append("")
    lines.append("Tap Confirm to pay, Refresh for a new rate, or Cancel.")
    return "\n".join(lines)


def expired_text() -> str:
    return (
        "Quote expired.\n"
        "Code: QUOTE_EXPIRED\n"
        "The rate is only firm for a short window. Nothing was sent.\n\n"
        "No money moved.\n"
        "Run /pay again for a fresh quote."
    )


def cancelled_text() -> str:
    return "Cancelled.\nCode: CANCELLED\nNo money moved."


def paid_text(
    payout: Mapping[str, Any],
    *,
    payee_name: str | None = None,
    receipt_url: str | None = None,
) -> str:
    amount_in = int(_first(payout, "amount_in_usdc", default=0))
    amount_out = int(_first(payout, "amount_out_cngn", default=0))
    txid = _first(payout, "txid")
    status = str(_first(payout, "status", default="settled"))
    who = payee_name or short_wallet(str(_first(payout, "payee_id", default="")))
    lines = ["Paid ✅", f"{format_usdc(amount_in)} → {format_ngn(amount_out)}"]
    if who:
        lines.append(f"To: {who}")
    if status and status != "settled":
        lines.append(f"Status: {STATUS_LABELS.get(status, status)}")
    if txid:
        lines.append(f"Tx: {txid}")
    if receipt_url:
        lines.append(f"Receipt: {receipt_url}")
    lines.append("")
    lines.append("Devnet receipt. Test funds.")
    return "\n".join(lines)


def failure_text(code: str, message: str | None = None) -> str:
    reason = ERROR_REASONS.get(code) or (message or "The payout failed.")
    lines = ["Payout failed.", f"Code: {code}", reason, "", "No money moved."]
    if code == "UNKNOWN_OUTCOME":
        lines.append("Do not retry. Check the receipt or the explorer first.")
    return "\n".join(lines)


def signing_text(payout: Mapping[str, Any] | None, url: str) -> str:
    """One built payout, waiting for the payer's wallet signature."""

    lines = ["Payout ready to sign.", "Code: AUTH"]
    if payout:
        amount_in = int(_first(payout, "amount_in_usdc", default=0) or 0)
        amount_out = int(_first(payout, "amount_out_cngn", default=0) or 0)
        if amount_in or amount_out:
            lines.append(f"{format_usdc(amount_in)} \u2192 {format_ngn(amount_out)}")
    lines.extend(
        [
            "",
            "Open the payer app to sign:",
            url,
            "",
            "Telegram cannot sign a transaction for you. The app asks your "
            "wallet to approve this one payout.",
            "",
            "No money moved.",
        ]
    )
    return "\n".join(lines)


def signing_keyboard(url: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "Open payer app to sign", "url": url}]
        ]
    }



def held_text(
    payout: Mapping[str, Any] | None = None, *, reason: str | None = None
) -> str:
    lines = ["Payout held."]
    code: Any = None
    if payout:
        amount_in = int(_first(payout, "amount_in_usdc", default=0))
        amount_out = int(_first(payout, "amount_out_cngn", default=0))
        if amount_in or amount_out:
            lines.append(f"{format_usdc(amount_in)} → {format_ngn(amount_out)}")
        code = _first(payout, "error_code", "code")
    lines.append(f"Code: {code or 'HELD'}")
    lines.append(reason or "Waiting for your approval.")
    lines.append("")
    lines.append("Nothing was sent.")
    lines.append("")
    lines.append("No money moved.")
    return "\n".join(lines)


def status_text(
    payout: Mapping[str, Any],
    *,
    payee_name: str | None = None,
    receipt_url: str | None = None,
) -> str:
    status = str(_first(payout, "status", default="unknown"))
    lines = [
        "Last payout",
        f"Status: {STATUS_LABELS.get(status, status)}",
    ]
    amount_in = int(_first(payout, "amount_in_usdc", default=0))
    amount_out = int(_first(payout, "amount_out_cngn", default=0))
    if amount_in or amount_out:
        lines.append(f"Amount: {format_usdc(amount_in)} → {format_ngn(amount_out)}")
    if payee_name:
        lines.append(f"Payee: {payee_name}")
    txid = _first(payout, "txid")
    if txid:
        lines.append(f"Tx: {txid}")
    code = _first(payout, "error_code")
    if code:
        lines.append(f"Code: {code}")
    elif status in {"failed", "held", "unknown"}:
        lines.append(f"Code: {status.upper()}")
    updated = parse_epoch(_first(payout, "updated_at", "created_at"))
    if updated is not None:
        lines.append(f"Updated: {_date(updated)} {_utc_clock(updated)}")
    if receipt_url:
        lines.append(f"Receipt: {receipt_url}")
    if status in {"failed", "held"}:
        lines.extend(["", "No money moved."])
    if status == "unknown":
        lines.extend(["", "Do not retry. Check the receipt first."])
    return "\n".join(lines)


def no_payouts_text() -> str:
    return "No payouts yet. Run /pay or /payday to make one."


def receipt_text(receipt_url: str) -> str:
    return (
        "Last receipt\n"
        f"{receipt_url}\n\n"
        "Anyone can open it — no account needed. It recomputes the memo hash "
        "and shows both legs.\n\n"
        "Devnet receipt. Test funds."
    )


def no_receipt_text() -> str:
    return "No receipt yet. A receipt appears after a payout settles."


def rules_text(rule: Mapping[str, Any], *, wallet: str | None = None) -> str:
    lines = ["Your rules"]
    if wallet:
        lines[0] = f"Your rules — {short_wallet(wallet)}"
    per_payout = int(_first(rule, "per_payout_cap_usdc", default=0))
    weekly = int(_first(rule, "weekly_cap_usdc", default=0))
    min_rate = int(_first(rule, "min_rate_micro", default=0))
    threshold = int(_first(rule, "approval_threshold_usdc", default=0))
    allowlist = _first(rule, "payee_allowlist", default=[]) or []
    expires = parse_epoch(_first(rule, "expires_at"))
    version = _first(rule, "version")
    active = bool(_first(rule, "active", default=True))

    lines.append(f"Per payout: {format_usdc(per_payout)}")
    lines.append(f"Per week: {format_usdc(weekly)}")
    lines.append(f"Minimum rate: {format_rate(min_rate)}")
    lines.append(
        f"Ask me above: {format_usdc(threshold)}"
        if threshold
        else "Ask me above: not set"
    )
    try:
        allowed_count = len(list(allowlist))
    except TypeError:
        allowed_count = 0
    lines.append(f"Payees allowed: {allowed_count}")
    lines.append(f"Expires: {_date(expires)}")
    if version is not None:
        lines.append(f"Version: {version}")
    if not active:
        lines.append("Status: inactive")
    lines.append("")
    lines.append("These are the signed rules for this payer.")
    return "\n".join(lines)


def no_rules_text() -> str:
    return (
        "No rules yet — create and sign them in the web app.\n"
        "This bot will not quote a payout until the payer has signed rules."
    )


def rules_required_text() -> str:
    return (
        "Rules required.\n"
        "Code: RULES_REQUIRED\n"
        "No signed rules exist for this wallet, so nothing was quoted.\n"
        "Create and sign them in the web app, then run /pay again.\n\n"
        "No money moved."
    )


def rules_keyboard(url: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": "Create rules in the web app", "url": url}]
        ]
    }


def paused_text() -> str:
    return (
        "Payments paused for this chat.\n"
        "Code: DESK_PAUSED\n"
        "/rate still works. /resume when you want to pay again.\n\n"
        "No money moved."
    )


def resumed_text() -> str:
    return "Payments resumed for this chat."


def revoked_text() -> str:
    return (
        "Wallet unlinked and chat state cleared.\n"
        "This bot never held a key, so there is nothing else to revoke.\n\n"
        "No money moved."
    )


def pay_usage_text() -> str:
    return (
        "Pay\n\n"
        "/pay <amount> [payee]\n"
        "Example: /pay 5.00 Ada\n"
        "Example: /pay 5 <wallet>\n\n"
        "Amount is USDC; payee is a saved name or a wallet address. You get a "
        "firm quote, then Confirm. Nothing moves until you confirm."
    )


def invalid_amount_text(raw: str) -> str:
    return (
        f"Not an amount: {raw or '(empty)'}\n"
        "Code: VALIDATION\n"
        "Use USDC with up to 6 decimals, for example:\n"
        "/pay 5\n"
        "/pay 5.25 Ada\n\n"
        "No money moved."
    )


def payee_needed_text(names: Sequence[str]) -> str:
    lines = ["Which payee?", "Code: VALIDATION"]
    if names:
        lines.append("Saved payees:")
        for name in names[:20]:
            lines.append(f"• {name}")
        lines.append("")
        lines.append("Example: /pay 5 Ada")
    else:
        lines.append(
            "No saved payees. Add one in the app, or pass a wallet address:"
        )
        lines.append("/pay 5 <wallet>")
    lines.append("")
    lines.append("No money moved.")
    return "\n".join(lines)


def payee_not_found_text(raw: str, names: Sequence[str]) -> str:
    lines = [f"No payee matched: {raw}", "Code: NOT_FOUND"]
    if names:
        lines.append("Saved payees:")
        for name in names[:20]:
            lines.append(f"• {name}")
    lines.append("")
    lines.append("No money moved.")
    return "\n".join(lines)


def payday_empty_text() -> str:
    return (
        "No payday amounts yet.\n"
        "Code: NOT_FOUND\n"
        "I use the last amount you paid each person. Run /pay once, then /payday.\n\n"
        "No money moved."
    )


def payday_card(
    rows: Sequence[Mapping[str, Any]],
    *,
    total_in_usdc: int,
    total_out_cngn: int,
    token: str,
    expires_at: int | None = None,
    now: int | None = None,
) -> str:
    count = len(rows)
    lines = [f"Payday — {count} {'payout' if count == 1 else 'payouts'}"]
    for index, row in enumerate(rows, start=1):
        name = str(row.get("payee_name") or "payee")
        amount_in = int(row.get("amount_in_usdc") or 0)
        amount_out = int(row.get("amount_out_cngn") or 0)
        lines.append(
            f"{index}. {name} — {format_usdc(amount_in)} → {format_ngn(amount_out)}"
        )
    lines.append("")
    lines.append(f"Total: {format_usdc(total_in_usdc)} → {format_ngn(total_out_cngn)}")
    if expires_at is not None:
        remaining = expires_at - int(now if now is not None else _now())
        if remaining <= 0:
            lines.append("Quotes: expired — run /payday again.")
            lines.append("Code: QUOTE_EXPIRED")
            lines.append("")
            lines.append("No money moved.")
        else:
            lines.append(f"Quotes expire in {format_duration(remaining)}.")
    lines.append("")
    lines.append(
        "One tap prepares every line separately. Each payout is signed in the app."
    )
    return "\n".join(lines)


def payday_summary_text(
    *,
    paid: int,
    failed: int,
    held: int = 0,
    expired: int = 0,
    receipts: Sequence[str] = (),
    failures: Sequence[str] = (),
) -> str:
    lines = ["Payday done."]
    lines.append(f"Paid: {paid}")
    if held:
        lines.append(f"Held: {held}")
    if expired:
        lines.append(f"Expired quotes: {expired}")
    if failed:
        lines.append(f"Failed: {failed}")
    if failures:
        for item in failures[:10]:
            lines.append(f"• {item}")
    if paid == 0:
        if expired and not failed and not held:
            lines.append("Code: QUOTE_EXPIRED")
        elif held and not failed:
            lines.append("Code: HELD")
        lines.append("")
        lines.append("No money moved.")
    if receipts:
        lines.append("")
        lines.append("Receipts:")
        shown = list(receipts)[:10]
        lines.extend(shown)
        if len(receipts) > len(shown):
            lines.append(f"… and {len(receipts) - len(shown)} more")
    return "\n".join(lines)


def payday_sign_text(
    rows: Sequence[Mapping[str, Any]],
    *,
    paid: int = 0,
    failed: int = 0,
    held: int = 0,
    expired: int = 0,
    failures: Sequence[str] = (),
) -> str:
    count = len(rows)
    lines = ["Payday ready to sign.", "Code: AUTH"]
    lines.append(
        f"{count} {'payout is' if count == 1 else 'payouts are'} built and waiting "
        "for your wallet."
    )
    for index, row in enumerate(rows, start=1):
        name = str(row.get("payee_name") or "payee")
        amount_in = int(row.get("amount_in_usdc") or 0)
        amount_out = int(row.get("amount_out_cngn") or 0)
        lines.append(
            f"{index}. {name} — {format_usdc(amount_in)} → {format_ngn(amount_out)}"
        )
        url = str(row.get("url") or "")
        if url:
            lines.append(f"   {url}")
    if paid:
        lines.append("")
        lines.append(f"Already settled: {paid}")
    for label, value in (("Held", held), ("Expired quotes", expired), ("Failed", failed)):
        if value:
            lines.append(f"{label}: {value}")
    for item in list(failures)[:5]:
        lines.append(f"• {item}")
    lines.append("")
    lines.append(
        "Telegram cannot sign a transaction for you. Sign each payout in the app; "
        "I will message this chat as each one settles."
    )
    lines.append("")
    lines.append("No money moved.")
    return "\n".join(lines)


def payday_sign_keyboard(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    buttons: list[list[dict[str, Any]]] = []
    for row in list(rows)[:10]:
        url = str(row.get("url") or "")
        if not url:
            continue
        name = str(row.get("payee_name") or "payout")
        buttons.append([{"text": f"Sign {name}", "url": url}])
    return {"inline_keyboard": buttons}


def vault_status_text(status: Mapping[str, Any]) -> str:
    configured = bool(status.get("configured"))
    lines = ["Mandate vault.", f"Configured: {'yes' if configured else 'no'}"]
    for label, key in (
        ("Mandate", "mandate"),
        ("Owner", "owner"),
        ("Vault token", "vault_token"),
    ):
        value = str(status.get(key) or "").strip()
        if value:
            lines.append(f"{label}: {value}")
    if configured:
        lines.append("")
        lines.append(
            "The agent can pay from this vault inside your signed caps. "
            "Use /auto 0.10 Ada to run one vault payout."
        )
    else:
        lines.append("")
        lines.append(
            "You do not have a vault yet. Create one in the web app at "
            "https://nairarail.okeyamy.xyz/vault-setup. Use /pay with your "
            "wallet until then."
        )
    return "\n".join(lines)


def autopay_usage_text() -> str:
    return (
        "Vault payout usage: /auto <amount USDC> <payee>\n"
        "Example: /auto 0.10 Ada\n\n"
        "The agent pays from your mandate vault, inside the caps you signed. "
        "No wallet signature is needed for this path."
    )


def autopay_card(
    payee_name: str,
    amount_in_usdc: int,
    *,
    token: str,
    expires_at: int | None = None,
    now: int | None = None,
) -> str:
    lines = [
        "Vault payout",
        f"{format_usdc(amount_in_usdc)} to {payee_name}",
        "",
        "The agent will check your signed caps and pay from the mandate vault.",
    ]
    if expires_at is not None:
        remaining = expires_at - int(now if now is not None else _now())
        if remaining <= 0:
            lines.append("This request expired. Run /auto again.")
        else:
            lines.append(f"Expires in {format_duration(remaining)}.")
    lines.append("")
    lines.append("No wallet signature is needed for this path.")
    return "\n".join(lines)


def autopay_keyboard(token: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "Run vault payout", "callback_data": f"autopay:{token}"},
                {"text": "Cancel", "callback_data": f"autopay_cancel:{token}"},
            ]
        ]
    }


def vault_paid_text(
    payout: Mapping[str, Any], *, payee_name: str, receipt_url: str | None = None
) -> str:
    lines = ["Vault paid ✅"]
    amount_in = int(payout.get("amount_in_usdc") or 0)
    amount_out = int(payout.get("amount_out_cngn") or 0)
    if amount_in or amount_out:
        lines.append(f"{format_usdc(amount_in)} → {format_ngn(amount_out)}")
    if payee_name:
        lines.append(payee_name)
    txid = str(payout.get("txid") or "").strip()
    if txid:
        lines.append(f"Tx: {txid}")
    if receipt_url:
        lines.append("")
        lines.append(f"Receipt: {receipt_url}")
    return "\n".join(lines)


def too_many_payday_text(limit: int) -> str:
    return (
        f"Too many payees for one /payday in this build (limit {limit}).\n"
        "Code: VALIDATION\n"
        "Split it into two runs.\n\n"
        "No money moved."
    )


def throttle_text() -> str:
    return "Slow down a moment. I will take the next request shortly."


# ---------------------------------------------------------------- menu/settings
def menu_text(*, linked: str | None = None) -> str:
    lines = ["NairaRail menu"]
    if linked:
        lines.append(f"Wallet: {short_wallet(linked)}")
    else:
        lines.append("Wallet: not linked — tap Settings, or run /connect.")
    lines.extend(
        [
            "",
            "Pay — quote one payout",
            "Payday — quote everyone you paid last time",
            "Status — the last payout",
            "Receipts — the last five receipts",
            "Rules — caps and allowlist",
            "Settings — wallet, limits, notifications, language",
            "Ask the assistant — quote, propose rules, pause or resume",
            "Help — every command",
            "",
            "Nothing moves until you confirm a quote.",
        ]
    )
    return "\n".join(lines)


def connect_intro_text(
    *,
    url: str,
    code: str,
    expires_in: int,
    already_linked: str | None = None,
) -> str:
    lines = ["Connect a wallet"]
    if already_linked:
        lines.append(f"Currently linked: {short_wallet(already_linked)}")
        lines.append("Signing a new wallet replaces it.")
        lines.append("")
    lines.extend(
        [
            "Open the link below on the device that holds your wallet:",
            "",
            url,
            "",
            "1. Connect Phantom or Solflare.",
            "2. Sign the message. It authorises the link only; it moves no funds.",
            "3. Come back here and tap Check connection.",
            "",
            f"Code: {code}",
            f"Expires: in {format_duration(expires_in)}. Single use.",
            "",
            "This bot never sees your private key.",
        ]
    )
    return "\n".join(lines)


def connect_linked_text(wallet: str) -> str:
    return (
        "Wallet linked.\n"
        f"{short_wallet(wallet)}\n\n"
        "The signature proved you own this address. This bot still holds no key: "
        "every payout is quoted and confirmed here, and the API keeps the money "
        "state.\n\n"
        "Try /menu, /rate or /pay 5.00 <payee>."
    )


def connect_expired_text() -> str:
    return (
        "The link code expired.\n"
        "Code: LINK_EXPIRED\n"
        "Codes are single use and short lived. Tap New link code or run /connect "
        "again.\n\n"
        "No money moved."
    )


def connect_unknown_code_text() -> str:
    return (
        "That link code is not recognised.\n"
        "Code: NOT_FOUND\n"
        "It may have expired, already been used, or belong to a bot restart. Tap "
        "New link code or run /connect again.\n\n"
        "No money moved."
    )


def connect_unavailable_text(code: str | None = None) -> str:
    resolved = code or "NOT_CONFIGURED"
    lines = [
        "Wallet linking is unavailable.",
        f"Code: {resolved}",
        "The link service did not answer, so no code was made.",
    ]
    if resolved == "NOT_CONFIGURED":
        lines.append(
            "Set NR_BOT_INTERNAL_TOKEN so the bot can call /v1/link/code."
        )
    lines.append("")
    lines.append("No money moved.")
    return "\n".join(lines)


def connect_already_linked_text(wallet: str) -> str:
    return (
        "Wallet already linked.\n"
        f"{short_wallet(wallet)}\n\n"
        "Run /connect relink to bind a different wallet.\n"
        "Run /settings to see limits and notifications."
    )


def connect_bad_code_text() -> str:
    return (
        "This link code is not available in this chat.\n"
        "Code: AUTH\n"
        "Run /connect for a fresh code.\n\n"
        "No money moved."
    )


def receipts_list_text(rows: Sequence[Mapping[str, Any]]) -> str:
    lines = [f"Receipts — last {len(rows)}", ""]
    for index, row in enumerate(rows, start=1):
        amount_out = int(row.get("amount_out_cngn") or 0)
        payee = str(row.get("payee_name") or "").strip()
        created = parse_epoch(row.get("created_at"))
        parts = [format_ngn(amount_out)]
        if payee:
            parts.append(payee)
        if created is not None:
            parts.append(_date(created))
        lines.append(f"{index}. {' · '.join(parts)}")
        lines.append(f"   {row.get('url')}")
    lines.extend(
        [
            "",
            "Anyone can open a receipt — no account needed. It recomputes the "
            "memo hash and shows both legs.",
            "",
            "Devnet receipts. Test funds.",
        ]
    )
    return "\n".join(lines)


def no_receipts_text() -> str:
    return (
        "No receipts yet.\n"
        "A receipt appears after a payout settles. Run /pay or /payday.\n\n"
        "No money moved."
    )


def settings_text(
    *,
    wallet: str | None,
    rate_source: str,
    per_payout_cap_usdc: int | None,
    weekly_cap_usdc: int | None,
    notifications: bool,
    language: str,
    dev_mode: bool,
) -> str:
    lines = ["Settings"]
    lines.append(f"Wallet: {short_wallet(wallet) if wallet else 'not linked'}")
    lines.append(f"Rate source: {rate_source}")
    if per_payout_cap_usdc is None and weekly_cap_usdc is None:
        lines.append("Limits: not set — create and sign rules in the web app")
    else:
        parts = []
        if per_payout_cap_usdc is not None:
            parts.append(f"{format_usdc(per_payout_cap_usdc)} per payout")
        if weekly_cap_usdc is not None:
            parts.append(f"{format_usdc(weekly_cap_usdc)} per week")
        lines.append(f"Limits: {' · '.join(parts)}")
    lines.append(f"Notifications: {'on' if notifications else 'off'}")
    lines.append(f"Language: {'English' if language == 'en' else language}")
    lines.append(f"Mode: {'devnet / dev mode' if dev_mode else 'devnet'}")
    lines.append("")
    lines.append("Settings are stored with this chat. /connect relink to change wallet.")
    return "\n".join(lines)


def approve_usage_text() -> str:
    return (
        "Usage: /approve <payout_id>\n"
        "Code: VALIDATION\n"
        "A held payout's id is on the message that announced the hold.\n\n"
        "No money moved."
    )


def approve_not_enabled_text(payout_id: str) -> str:
    return (
        "Approval is not enabled in this build.\n"
        "Code: APPROVAL_FLOW_DISABLED\n"
        f"The API has no approve endpoint, so held payout {payout_id} cannot be "
        "released from the bot. Nothing was signed or submitted.\n\n"
        "No money moved.\n"
        "Release it from the app once approval ships."
    )


def approve_wrong_state_text(payout: Mapping[str, Any]) -> str:
    payout_id = _first(payout, "id", "payout_id", default="")
    status = str(_first(payout, "status", default="unknown"))
    return (
        "Nothing to approve.\n"
        "Code: VALIDATION\n"
        f"Payout {payout_id or '(unknown)'} is {STATUS_LABELS.get(status, status)}.\n\n"
        "No money moved."
    )


def cancel_nothing_text() -> str:
    return (
        "No quote or draft to cancel in this chat.\n"
        "Code: NOT_FOUND\n"
        "Run /pay or /payday to start one.\n\n"
        "No money moved."
    )


def cancel_done_text(count: int) -> str:
    noun = "quote" if count == 1 else "quotes"
    return (
        f"Cancelled {count} pending {noun}.\n"
        "Code: CANCELLED\n"
        "The quotes are discarded, so their Confirm buttons no longer work.\n\n"
        "No money moved."
    )


# --------------------------------------------------------------- notifications
def _payout_amounts(event: Mapping[str, Any]) -> tuple[int, int]:
    return (
        int(_first(event, "amount_in_usdc", "usdc", "amount_in", default=0) or 0),
        int(_first(event, "amount_out_cngn", "cngn", "amount_out", default=0) or 0),
    )


def settled_notification(
    event: Mapping[str, Any], *, receipt_url: str | None = None
) -> str:
    amount_in, amount_out = _payout_amounts(event)
    payee = _first(event, "payee_name", "payee", "recipient")
    payout_id = _first(event, "payout_id", "id")
    lines = ["Payout settled ✅"]
    if amount_in or amount_out:
        lines.append(f"{format_usdc(amount_in)} → {format_ngn(amount_out)}")
    if payee:
        lines.append(f"To: {payee}")
    if payout_id:
        lines.append(f"Payout: {payout_id}")
    if receipt_url:
        lines.append(f"Receipt: {receipt_url}")
    lines.append("")
    lines.append("Devnet receipt. Test funds.")
    return "\n".join(lines)


def failed_notification(event: Mapping[str, Any]) -> str:
    code = str(_first(event, "error_code", "code", default="CHAIN_ERROR"))
    return failure_text(code, _first(event, "message", "reason"))


def held_notification(event: Mapping[str, Any]) -> str:
    code = _first(event, "error_code", "code")
    reason = _first(event, "message", "reason")
    if not reason and code == "RATE_TOO_LOW":
        reason = "The rate is below your minimum."
    return held_text(event, reason=str(reason) if reason else None)


def quote_expired_notification(event: Mapping[str, Any]) -> str:
    return (
        "Quote expired.\n"
        "Code: QUOTE_EXPIRED\n"
        "The rate is no longer firm. Nothing was sent.\n\n"
        "No money moved.\n"
        "Run /pay for a fresh quote."
    )


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


__all__ = [
    "ERROR_REASONS",
    "format_duration",
    "format_ngn",
    "format_rate",
    "format_spread",
    "format_usdc",
    "parse_epoch",
    "short_wallet",
]

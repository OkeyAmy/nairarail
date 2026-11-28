"""Integer-only formatting for base-unit amounts and micro rates.

Amounts cross this layer as integer base units (6 decimals) and rates as
integer micro NGN per USD (``1400_000000``). No floats are used for money.
"""

from __future__ import annotations

from typing import Any

DECIMALS = 6
NGN = "\u20a6"  # ₦


def to_int(value: Any) -> int | None:
    """Best-effort integer conversion for values read back from SQLite/JSON."""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("ascii", "ignore")
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return int(float(text))
    except ValueError:
        return None


def format_base_units(value: Any, decimals: int = DECIMALS, group: bool = True) -> str:
    """Render integer base units as a decimal string, trimming trailing zeros."""
    number = to_int(value)
    if number is None:
        return "\u2014"
    decimals = max(int(decimals), 0)
    sign = "-" if number < 0 else ""
    digits = str(abs(number))
    if decimals == 0:
        whole, frac = digits, ""
    else:
        digits = digits.zfill(decimals + 1)
        whole, frac = digits[:-decimals], digits[-decimals:].rstrip("0")
    if group:
        whole = f"{int(whole):,}"
    return f"{sign}{whole}.{frac}" if frac else f"{sign}{whole}"


def format_rate(value: Any, group: bool = True) -> str | None:
    """Render a rate that is either micro NGN/USD or plain NGN/USD.

    Quotes carry ``rate_micro`` (1_400_000_000 for 1,400). Memos carry a plain
    integer (``"1400"``). Values above 100,000 are treated as micro; naira per
    dollar has never been anywhere near that in this corridor.
    """
    number = to_int(value)
    if number is None:
        return None
    if abs(number) > 100_000:
        return format_base_units(number, DECIMALS, group=group)
    return f"{number:,}" if group else str(number)


def derive_rate_micro(amount_in_usdc: Any, amount_out_cngn: Any) -> int | None:
    """Derive micro NGN/USD from two base-unit legs (both 6 decimals)."""
    amount_in = to_int(amount_in_usdc)
    amount_out = to_int(amount_out_cngn)
    if not amount_in or amount_in <= 0 or amount_out is None:
        return None
    return (amount_out * 1_000_000) // amount_in


def format_percent_from_bps(bps: Any) -> str | None:
    number = to_int(bps)
    if number is None:
        return None
    whole, frac = divmod(abs(number), 100)
    sign = "-" if number < 0 else ""
    if frac:
        return f"{sign}{whole}.{frac:02d}%"
    return f"{sign}{whole}%"

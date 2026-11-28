"""Receipt verification against the chain adapter.

The page never trusts a stored ``verified`` flag. It:

1. takes the memo text from the store (or the chain, whichever is authoritative),
2. recomputes the SHA-256 in Python,
3. calls ``NR_CHAIN_URL /verify-receipt`` with the txid and hash,
4. compares the stored, recomputed and chain hashes plus the transfer legs.

States: ``verified``, ``mismatch``, ``not-found``, ``unavailable``. A chain
outage is reported as ``unavailable`` -- never as verified.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any

import httpx

from .format import to_int
from .store import normalize_legs

DEFAULT_CHAIN_URL = "http://127.0.0.1:8791"
DEFAULT_TIMEOUT = 5.0

VERIFIED = "verified"
MISMATCH = "mismatch"
NOT_FOUND = "not-found"
UNAVAILABLE = "unavailable"


def chain_url() -> str:
    return (os.environ.get("NR_CHAIN_URL") or DEFAULT_CHAIN_URL).rstrip("/")


def chain_timeout() -> float:
    try:
        return float(os.environ.get("NR_PUBLIC_CHAIN_TIMEOUT", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def memo_text(memo: Any) -> str | None:
    """Return the exact memo string, or a stable JSON encoding for objects."""
    if memo is None:
        return None
    if isinstance(memo, str):
        return memo
    if isinstance(memo, (bytes, bytearray)):
        return bytes(memo).decode("utf-8", "replace")
    if isinstance(memo, (dict, list)):
        return json.dumps(memo, separators=(",", ":"), ensure_ascii=False)
    return str(memo)


def call_chain_verify(txid: str, memo_hash: str | None) -> dict[str, Any]:
    """POST /verify-receipt and classify the outcome.

    Returns ``{"status": "ok"|"not_found"|"unavailable", "body": dict|None,
    "detail": str|None}``. ``status == "ok"`` only for an HTTP 2xx JSON object.
    """
    url = f"{chain_url()}/verify-receipt"
    payload: dict[str, Any] = {"txid": txid}
    if memo_hash:
        payload["memo_hash"] = memo_hash

    try:
        with httpx.Client(timeout=chain_timeout()) as client:
            response = client.post(url, json=payload)
    except httpx.TimeoutException:
        return {
            "status": UNAVAILABLE,
            "body": None,
            "detail": f"chain verification timed out at {chain_url()}",
        }
    except httpx.HTTPError as exc:
        return {
            "status": UNAVAILABLE,
            "body": None,
            "detail": f"chain verification unreachable at {chain_url()} ({type(exc).__name__})",
        }

    if response.status_code == 404:
        return {
            "status": NOT_FOUND,
            "body": None,
            "detail": "the chain has no transaction with this txid",
        }
    if response.status_code >= 500:
        return {
            "status": UNAVAILABLE,
            "body": None,
            "detail": f"chain verification returned HTTP {response.status_code}",
        }
    try:
        body = response.json()
    except ValueError:
        return {
            "status": UNAVAILABLE,
            "body": None,
            "detail": f"chain verification returned non-JSON (HTTP {response.status_code})",
        }
    if not isinstance(body, dict):
        return {
            "status": UNAVAILABLE,
            "body": None,
            "detail": "chain verification returned an unexpected body",
        }
    if response.status_code >= 400:
        detail = body.get("error") or body.get("message") or f"HTTP {response.status_code}"
        return {"status": UNAVAILABLE, "body": body, "detail": str(detail)}
    return {"status": "ok", "body": body, "detail": None}


def _leg_totals(legs: Any) -> dict[str, int]:
    """Sum transfer amounts per mint. Legs without an amount are ignored."""
    totals: dict[str, int] = {}
    for leg in legs or []:
        if not isinstance(leg, dict):
            continue
        amount = to_int(leg.get("amount"))
        if amount is None:
            continue
        mint = str(leg.get("mint") or "")
        totals[mint] = totals.get(mint, 0) + amount
    return totals


def _compare_legs(
    stored: list[dict[str, Any]], chain: list[dict[str, Any]]
) -> str | None:
    stored_totals = _leg_totals(stored)
    chain_totals = _leg_totals(chain)
    if not stored_totals or not chain_totals:
        return None
    if not set(stored_totals) & set(chain_totals):
        # Different mint notation (symbol vs address); nothing reliable to compare.
        return None
    if stored_totals != chain_totals:
        parts = []
        for mint in sorted(set(stored_totals) | set(chain_totals)):
            parts.append(
                f"{mint[:8] or 'unknown'}: stored {stored_totals.get(mint, 0)} / chain {chain_totals.get(mint, 0)}"
            )
        return "transfer legs differ (" + "; ".join(parts) + ")"
    return None


def verify_receipt(view: dict[str, Any]) -> dict[str, Any]:
    """Verify one receipt view. Always returns a dict with ``state``."""
    stored_hash = view.get("memo_hash")
    stored_hash = str(stored_hash).strip().lower() if stored_hash else None
    stored_memo = memo_text(view.get("memo"))
    computed_hash = sha256_hex(stored_memo) if stored_memo is not None else None
    txid = view.get("txid")
    checked_at = datetime.now(timezone.utc).isoformat()

    def result(state: str, detail: str, **extra: Any) -> dict[str, Any]:
        payload = {
            "state": state,
            "ok": state == VERIFIED,
            "detail": detail,
            "memo_text": stored_memo,
            "computed_hash": computed_hash,
            "stored_hash": stored_hash,
            "chain_hash": None,
            "chain_computed_hash": None,
            "chain_memo": None,
            "chain_status": None,
            "chain_ok": None,
            "chain_slot": None,
            "chain_legs": [],
            "slot_note": None,
            "checked_at": checked_at,
        }
        payload.update(extra)
        return payload

    if not txid:
        return result(
            MISMATCH,
            "this receipt has no transaction id, so it cannot be checked on chain",
        )

    chain = call_chain_verify(str(txid), stored_hash or computed_hash)
    if chain["status"] == UNAVAILABLE:
        return result(
            UNAVAILABLE,
            chain["detail"] or "chain verification is unavailable",
            chain_status=UNAVAILABLE,
        )
    if chain["status"] == NOT_FOUND:
        return result(
            NOT_FOUND,
            chain["detail"] or "transaction not found on chain",
            chain_status=NOT_FOUND,
        )

    body = chain["body"] or {}
    chain_memo = memo_text(body.get("memo"))
    chain_hash = body.get("memo_hash")
    chain_hash = str(chain_hash).strip().lower() if chain_hash else None
    chain_computed = sha256_hex(chain_memo) if chain_memo is not None else None
    chain_legs = normalize_legs(body.get("legs"))
    chain_slot = body.get("slot")

    hashes = {
        "stored": stored_hash,
        "recomputed": computed_hash,
        "chain": chain_hash,
        "chain_recomputed": chain_computed,
    }
    present = {name: value for name, value in hashes.items() if value}
    detail_bits: list[str] = []
    mismatch = False

    if body.get("ok") is not True:
        mismatch = True
        detail_bits.append(
            "the chain did not confirm this receipt"
            + (f": {body.get('error') or body.get('detail')}" if (body.get("error") or body.get("detail")) else "")
        )

    if len(set(present.values())) > 1:
        mismatch = True
        detail_bits.append("memo hashes disagree")

    if chain_hash is None and chain_computed is None:
        mismatch = True
        detail_bits.append("the chain did not return a memo hash")

    if not computed_hash:
        mismatch = True
        detail_bits.append("the receipt has no memo to hash")
    elif stored_hash and computed_hash != stored_hash:
        mismatch = True
        detail_bits.append("the stored memo does not hash to the stored memo_hash")
    if chain_memo is not None and chain_computed and computed_hash and chain_computed != computed_hash:
        mismatch = True
        detail_bits.append("the memo on chain differs from the stored memo")

    if not present:
        mismatch = True
        detail_bits.append("no memo hash is available from the receipt or the chain")

    leg_problem = _compare_legs(view.get("legs") or [], chain_legs)
    if leg_problem:
        mismatch = True
        detail_bits.append(leg_problem)

    slot_note = None
    stored_slot = to_int(view.get("slot"))
    chain_slot_int = to_int(chain_slot)
    if stored_slot is not None and chain_slot_int is not None and stored_slot != chain_slot_int:
        slot_note = f"stored slot {stored_slot} differs from chain slot {chain_slot_int}"

    common: dict[str, Any] = {
        "chain_hash": chain_hash,
        "chain_computed_hash": chain_computed,
        "chain_memo": chain_memo,
        "chain_status": "ok",
        "chain_ok": body.get("ok"),
        "chain_slot": chain_slot,
        "chain_legs": chain_legs,
        "slot_note": slot_note,
    }

    if mismatch:
        detail = "; ".join(dict.fromkeys(detail_bits)) or "receipt could not be verified"
        return result(MISMATCH, detail, **common)

    detail = "memo hash matches the receipt and the transaction on chain"
    if slot_note:
        detail += f"; note: {slot_note}"
    return result(VERIFIED, detail, **common)

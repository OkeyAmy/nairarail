"""Read-only SQLite access for the public receipt and metrics surfaces.

The public layer must not depend on another agent's Python objects, so it reads
the database named by ``NR_DB`` directly. Column and table names are resolved
case-insensitively, and missing optional columns/tables degrade to ``None``
instead of raising.

Owned by B5. Never writes to the database.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from .format import format_base_units, to_int

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = "backend/var/nairarail.db"

USDC_MINT = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
CNGN_MINT = "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg"


class StoreUnavailable(RuntimeError):
    """The SQLite database is missing, unreadable or not a database."""


def db_path() -> Path:
    """Resolve ``NR_DB`` against the cwd, then the repo root, then the default."""
    raw = os.environ.get("NR_DB") or DEFAULT_DB
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    from_cwd = Path.cwd() / path
    if from_cwd.exists():
        return from_cwd
    from_root = REPO_ROOT / path
    if from_root.exists():
        return from_root
    return from_cwd


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    path = db_path()
    if not path.is_file():
        raise StoreUnavailable(f"receipt database not found at {path}")
    try:
        conn = sqlite3.connect(str(path), timeout=5.0)
    except sqlite3.Error as exc:  # pragma: no cover - environment dependent
        raise StoreUnavailable(str(exc)) from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        yield conn
    except sqlite3.Error as exc:
        raise StoreUnavailable(str(exc)) from exc
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Schema discovery
# --------------------------------------------------------------------------- #


def _table_map(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
    ).fetchall()
    return {str(row[0]).lower(): str(row[0]) for row in rows}


def _find_table(tables: dict[str, str], *candidates: str) -> str | None:
    for candidate in candidates:
        key = candidate.lower()
        if key in tables:
            return tables[key]
    # Tolerate prefixed names such as ``nr_payees`` or ``public_receipts``.
    for candidate in candidates:
        suffix = "_" + candidate.lower()
        for key, actual in tables.items():
            if key.endswith(suffix):
                return actual
    return None


def _columns(conn: sqlite3.Connection, table: str) -> dict[str, str]:
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return {str(row[1]).lower(): str(row[1]) for row in rows}


def _pick(columns: dict[str, str], *candidates: str) -> str | None:
    for candidate in candidates:
        if candidate in columns:
            return columns[candidate]
    return None


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {str(key).lower(): row[key] for key in row.keys()}


def _fetch_by_id(
    conn: sqlite3.Connection,
    tables: dict[str, str],
    candidates: Iterable[str],
    value: Any,
    id_columns: Iterable[str] = ("id",),
) -> dict[str, Any] | None:
    if value is None or value == "":
        return None
    table = _find_table(tables, *candidates)
    if not table:
        return None
    id_column = _pick(_columns(conn, table), *id_columns)
    if not id_column:
        return None
    row = conn.execute(
        f'SELECT * FROM "{table}" WHERE CAST("{id_column}" AS TEXT) = ? LIMIT 1',
        (str(value).strip(),),
    ).fetchone()
    return _row_dict(row) if row is not None else None


# --------------------------------------------------------------------------- #
# Value normalisation
# --------------------------------------------------------------------------- #


def parse_memo(memo: Any) -> dict[str, Any] | None:
    if isinstance(memo, dict):
        return memo
    if isinstance(memo, (bytes, bytearray)):
        memo = bytes(memo).decode("utf-8", "replace")
    if isinstance(memo, str):
        try:
            parsed = json.loads(memo)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _decode_json(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def normalize_legs(legs: Any) -> list[dict[str, Any]]:
    """Normalise the chain adapter's legs into a flat list of transfers."""
    if isinstance(legs, (bytes, bytearray, str)):
        legs = _decode_json(legs)
    if isinstance(legs, dict):
        legs = [legs]
    if not isinstance(legs, list):
        return []

    result: list[dict[str, Any]] = []
    for leg in legs:
        if not isinstance(leg, dict):
            continue
        info = leg.get("info") if isinstance(leg.get("info"), dict) else leg
        token_amount = info.get("tokenAmount")
        amount = info.get("amount")
        decimals = info.get("decimals")
        if isinstance(token_amount, dict):
            amount = token_amount.get("amount", amount)
            decimals = token_amount.get("decimals", decimals)
        try:
            decimals_int = int(decimals) if decimals is not None else 6
        except (TypeError, ValueError):
            decimals_int = 6
        result.append(
            {
                "program": leg.get("program") or info.get("program"),
                "mint": info.get("mint"),
                "source": info.get("source"),
                "destination": info.get("destination"),
                "authority": info.get("authority"),
                "amount": None if amount is None else str(amount),
                "decimals": decimals_int,
            }
        )
    return result


def _legs_from_table(
    conn: sqlite3.Connection, tables: dict[str, str], receipt: dict[str, Any]
) -> list[dict[str, Any]] | None:
    """Fallback for stores that keep legs in their own table."""
    table = _find_table(tables, "receipt_legs", "legs")
    if not table:
        return None
    columns = _columns(conn, table)
    fk = _pick(columns, "receipt_id", "receipt", "receiptId".lower())
    if not fk:
        return None
    query = (
        f'SELECT * FROM "{table}" WHERE CAST("{fk}" AS TEXT) = ?'
    )
    try:
        rows = conn.execute(query + " ORDER BY rowid", (str(receipt.get("id")),)).fetchall()
    except sqlite3.Error:
        try:
            rows = conn.execute(query, (str(receipt.get("id")),)).fetchall()
        except sqlite3.Error:
            return None
    if not rows:
        return None
    legs = []
    for row in rows:
        data = _row_dict(row)
        legs.append(
            {
                "program": data.get("program") or "spl-token",
                "mint": data.get("mint"),
                "source": data.get("source"),
                "destination": data.get("destination"),
                "authority": data.get("authority"),
                "amount": data.get("amount") or data.get("amount_base_units"),
                "decimals": data.get("decimals", 6),
            }
        )
    return normalize_legs(legs)


def _find_receipt(
    conn: sqlite3.Connection, tables: dict[str, str], receipt_id: str
) -> dict[str, Any] | None:
    table = _find_table(tables, "receipts", "receipt")
    if not table:
        return None
    columns = _columns(conn, table)
    id_column = _pick(columns, "id", "receipt_id")
    if not id_column:
        return None

    lookups: list[tuple[str, str]] = [(id_column, receipt_id)]
    for alias in ("txid", "tx_hash", "signature"):
        if alias in columns:
            lookups.append((columns[alias], receipt_id))
            break
    if "payout_id" in columns:
        lookups.append((columns["payout_id"], receipt_id))

    for column, value in lookups:
        row = conn.execute(
            f'SELECT * FROM "{table}" WHERE CAST("{column}" AS TEXT) = ? LIMIT 1',
            (value,),
        ).fetchone()
        if row is not None:
            return _row_dict(row)
    return None


# --------------------------------------------------------------------------- #
# Receipt view
# --------------------------------------------------------------------------- #


def _first(*values: Any) -> Any:
    for value in values:
        if value is None or value == "" or value == []:
            continue
        return value
    return None


def load_receipt_view(receipt_id: str) -> dict[str, Any] | None:
    """Load one receipt plus its payout/payee/quote context.

    Returns ``None`` when the id is not a receipt, payout or txid in the store.
    Raises :class:`StoreUnavailable` when the database cannot be read.
    """
    raw_id = str(receipt_id).strip()
    if not raw_id or len(raw_id) > 256:
        return None

    with connect() as conn:
        tables = _table_map(conn)
        receipt = _find_receipt(conn, tables, raw_id)
        if receipt is None:
            return None
        payout = _fetch_by_id(conn, tables, ("payouts", "payout"), receipt.get("payout_id"))
        payee = _fetch_by_id(
            conn, tables, ("payees", "payee"), (payout or {}).get("payee_id")
        )
        quote = _fetch_by_id(
            conn, tables, ("quotes", "quote"), (payout or {}).get("quote_id")
        )
        if not receipt.get("legs"):
            legs = _legs_from_table(conn, tables, receipt)
            if legs:
                receipt["legs"] = legs

    payout = payout or {}
    payee = payee or {}
    quote = quote or {}
    memo_fields = parse_memo(receipt.get("memo")) or {}

    amount_in = _first(
        memo_fields.get("usdc"),
        payout.get("amount_in_usdc"),
        quote.get("amount_in_usdc"),
    )
    amount_out = _first(
        memo_fields.get("cngn"),
        payout.get("amount_out_cngn"),
        quote.get("amount_out_cngn"),
    )

    rate_value: Any = None
    rate_source: str | None = None
    if quote.get("rate_micro") is not None:
        rate_value, rate_source = quote["rate_micro"], "quote"
    elif memo_fields.get("rate_micro") is not None:
        rate_value, rate_source = memo_fields["rate_micro"], "memo"
    elif memo_fields.get("rate") is not None:
        rate_value, rate_source = memo_fields["rate"], "memo"

    memo_hash = _first(
        receipt.get("memo_hash"),
        receipt.get("memo_sha256"),
        receipt.get("hash"),
    )

    return {
        "id": str(_first(receipt.get("id"), receipt.get("receipt_id"), raw_id)),
        "payout_id": _first(receipt.get("payout_id"), payout.get("id")),
        "txid": _first(receipt.get("txid"), receipt.get("tx_hash"), payout.get("txid")),
        "slot": _first(receipt.get("slot"), receipt.get("block_slot")),
        "memo": receipt.get("memo"),
        "memo_json": memo_fields or None,
        "memo_hash": str(memo_hash) if memo_hash is not None else None,
        "legs": normalize_legs(receipt.get("legs")),
        "verified": receipt.get("verified"),
        "verified_at": receipt.get("verified_at"),
        "created_at": _first(
            receipt.get("created_at"),
            payout.get("created_at"),
            memo_fields.get("ts"),
        ),
        "payer": _first(memo_fields.get("payer"), payout.get("payer")),
        "recipient": _first(memo_fields.get("recipient"), payee.get("wallet")),
        "payee_name": payee.get("name"),
        "payee_wallet": payee.get("wallet"),
        "amount_in_usdc": amount_in,
        "amount_out_cngn": amount_out,
        "rate_value": rate_value,
        "rate_source": rate_source,
        "fee_usdc": _first(quote.get("fee_usdc"), payout.get("fee_usdc")),
        "spread_bps": _first(quote.get("spread_bps"), payout.get("spread_bps")),
        "min_out_cngn": _first(quote.get("min_out_cngn"), payout.get("min_out_cngn")),
        "payout_status": payout.get("status"),
        "desk": _first(quote.get("desk"), payout.get("desk")),
    }


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #


def _count(conn: sqlite3.Connection, tables: dict[str, str], *candidates: str) -> int:
    table = _find_table(tables, *candidates)
    if not table:
        return 0
    try:
        row = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
    except sqlite3.Error:
        return 0
    return int(row[0]) if row and row[0] is not None else 0


def _empty_metrics(path: Path, available: bool, detail: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": True,
        "available": available,
        "db": str(path),
        "payees": 0,
        "quotes": 0,
        "payouts": {"total": 0, "by_status": {}},
        "receipts": 0,
        "volume_usdc": format_base_units(0),
        "volume_cngn": format_base_units(0),
        "volume_usdc_base": 0,
        "volume_cngn_base": 0,
        "cluster": os.environ.get("NR_CLUSTER", "devnet"),
        "dev_mode": os.environ.get("NR_DEV_MODE", "1") not in ("0", "false", "False"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    if detail:
        payload["detail"] = detail
    return payload


def metrics_snapshot() -> dict[str, Any]:
    """Counters for ``GET /v1/metrics``. Never raises."""
    path = db_path()
    if not path.is_file():
        return _empty_metrics(path, available=False, detail="database not found")

    try:
        with connect() as conn:
            tables = _table_map(conn)
            payees = _count(conn, tables, "payees", "payee")
            quotes = _count(conn, tables, "quotes", "quote")
            receipts = _count(conn, tables, "receipts", "receipt")

            payouts_total = 0
            by_status: dict[str, int] = {}
            volume_usdc_base = 0
            volume_cngn_base = 0

            payouts_table = _find_table(tables, "payouts", "payout")
            if payouts_table:
                columns = _columns(conn, payouts_table)
                status_column = _pick(columns, "status", "state")
                try:
                    if status_column:
                        rows = conn.execute(
                            f'SELECT "{status_column}", COUNT(*) FROM "{payouts_table}" '
                            f'GROUP BY "{status_column}"'
                        ).fetchall()
                        for status, count in rows:
                            key = str(status) if status not in (None, "") else "unknown"
                            by_status[key] = by_status.get(key, 0) + int(count)
                    else:
                        row = conn.execute(
                            f'SELECT COUNT(*) FROM "{payouts_table}"'
                        ).fetchone()
                        if row:
                            by_status["unknown"] = int(row[0])
                    payouts_total = sum(by_status.values())
                except sqlite3.Error:
                    pass

                amount_in_column = _pick(
                    columns, "amount_in_usdc", "amount_in", "usdc"
                )
                amount_out_column = _pick(
                    columns, "amount_out_cngn", "amount_out", "cngn"
                )
                settled_statuses = ("settled", "paid", "completed", "complete")
                where = ""
                params: tuple[Any, ...] = ()
                if status_column:
                    placeholders = ", ".join("?" for _ in settled_statuses)
                    where = f' WHERE LOWER(CAST("{status_column}" AS TEXT)) IN ({placeholders})'
                    params = settled_statuses

                for column, target in (
                    (amount_in_column, "usdc"),
                    (amount_out_column, "cngn"),
                ):
                    if not column:
                        continue
                    try:
                        row = conn.execute(
                            f'SELECT SUM(CAST("{column}" AS INTEGER)) '
                            f'FROM "{payouts_table}"' + where,
                            params,
                        ).fetchone()
                    except sqlite3.Error:
                        continue
                    value = to_int(row[0]) if row and row[0] is not None else 0
                    value = value or 0
                    if target == "usdc":
                        volume_usdc_base = value
                    else:
                        volume_cngn_base = value
    except StoreUnavailable as exc:
        return _empty_metrics(path, available=False, detail=str(exc))

    return {
        "ok": True,
        "available": True,
        "db": str(path),
        "payees": payees,
        "quotes": quotes,
        "payouts": {"total": payouts_total, "by_status": by_status},
        "receipts": receipts,
        "volume_usdc": format_base_units(volume_usdc_base),
        "volume_cngn": format_base_units(volume_cngn_base),
        "volume_usdc_base": volume_usdc_base,
        "volume_cngn_base": volume_cngn_base,
        "cluster": os.environ.get("NR_CLUSTER", "devnet"),
        "dev_mode": os.environ.get("NR_DEV_MODE", "1") not in ("0", "false", "False"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

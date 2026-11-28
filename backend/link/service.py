"""Link codes, signed messages and wallet binding.

A code is 8 characters from an unambiguous alphabet (no ``0/O/1/I``), valid for
10 minutes and single use. The signed message is line-oriented and starts with a
fixed header so a signature collected somewhere else cannot be replayed here:

    NairaRail link
    Code: <code>
    Wallet: <base58 pubkey>
    Issued: <ISO-8601 UTC>

``Issued`` is produced by the browser at signing time. The server validates its
shape but treats the code expiry -- not the timestamp -- as the freshness gate,
so a phone with a skewed clock still works.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import os
import re
import secrets
import sqlite3
import time
from typing import Any, Callable

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

from .store import LinkCode, LinkStore, get_store

CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE_LENGTH = 8
DEFAULT_TTL_SECONDS = 600
MESSAGE_HEADER = "NairaRail link"
DEFAULT_PUBLIC_URL = "http://127.0.0.1:8790"

CODE_RE = re.compile(r"^[2-9A-HJ-NP-Z]{6,8}$", re.IGNORECASE)
WALLET_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
_ISSUED_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$"
)

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {char: index for index, char in enumerate(_B58_ALPHABET)}

_BOT_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")


class LinkError(RuntimeError):
    """A typed, client-safe failure. ``str(exc)`` never contains secrets."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.status = int(status)

    def as_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "message": self.message}


# --------------------------------------------------------------------- base58
def base58_encode(raw: bytes) -> str:
    number = int.from_bytes(raw, "big")
    encoded: list[str] = []
    while number:
        number, remainder = divmod(number, 58)
        encoded.append(_B58_ALPHABET[remainder])
    padding = len(raw) - len(raw.lstrip(b"\x00"))
    return "1" * padding + "".join(reversed(encoded))


def base58_decode(value: str) -> bytes:
    text = str(value).strip()
    if not text:
        raise ValueError("empty base58 string")
    number = 0
    for char in text:
        index = _B58_INDEX.get(char)
        if index is None:
            raise ValueError("invalid base58 character")
        number = number * 58 + index
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    padding = len(text) - len(text.lstrip("1"))
    return b"\x00" * padding + body


# ---------------------------------------------------------------------- message
def build_message(code: str, wallet: str, issued: str) -> str:
    return (
        f"{MESSAGE_HEADER}\n"
        f"Code: {str(code).strip().upper()}\n"
        f"Wallet: {str(wallet).strip()}\n"
        f"Issued: {str(issued).strip()}"
    )


def parse_message(message: str) -> tuple[str, str, str]:
    """Validate the exact message shape and return ``(code, wallet, issued)``."""

    if not isinstance(message, str):
        raise LinkError("VALIDATION", "The signed message is missing.")
    text = message.replace("\r\n", "\n").strip("\n")
    lines = text.split("\n")
    if len(lines) != 4 or lines[0].strip() != MESSAGE_HEADER:
        raise LinkError("VALIDATION", "The signed message is not a NairaRail link message.")

    fields: dict[str, str] = {}
    for line in lines[1:]:
        label, separator, value = line.partition(": ")
        if not separator:
            raise LinkError("VALIDATION", "The signed message is malformed.")
        fields[label.strip()] = value.strip()

    if set(fields) != {"Code", "Wallet", "Issued"}:
        raise LinkError("VALIDATION", "The signed message is malformed.")

    code = fields["Code"].upper()
    wallet = fields["Wallet"]
    issued = fields["Issued"]
    if not CODE_RE.match(code):
        raise LinkError("VALIDATION", "The signed message has an invalid code.")
    if not WALLET_RE.match(wallet):
        raise LinkError("VALIDATION", "The signed message has an invalid wallet.")
    if not _ISSUED_RE.match(issued):
        raise LinkError("VALIDATION", "The signed message has an invalid timestamp.")
    return code, wallet, issued


def _decode_signature(signature: str) -> bytes:
    """Accept base64 (preferred) or base58 signatures; require 64 bytes."""

    if not isinstance(signature, str) or not signature.strip():
        raise LinkError("BAD_SIGNATURE", "The signature is missing.")
    text = signature.strip()

    padded = text + "=" * (-len(text) % 4)
    try:
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raw = None
    if raw is not None and len(raw) == 64:
        return raw

    try:
        raw = base58_decode(text)
    except ValueError as exc:
        raise LinkError("BAD_SIGNATURE", "The signature could not be decoded.") from exc
    if len(raw) != 64:
        raise LinkError("BAD_SIGNATURE", "The signature could not be decoded.")
    return raw


def _wallet_key(wallet: str) -> bytes:
    if not WALLET_RE.match(str(wallet).strip()):
        raise LinkError("VALIDATION", "Wallet is not a valid Solana address.")
    try:
        raw = base58_decode(wallet)
    except ValueError as exc:
        raise LinkError("VALIDATION", "Wallet is not a valid Solana address.") from exc
    if len(raw) != 32:
        raise LinkError("VALIDATION", "Wallet is not a valid Solana address.")
    return raw


def verify_signature(wallet: str, message: str, signature: str) -> None:
    key_bytes = _wallet_key(wallet)
    raw_signature = _decode_signature(signature)
    try:
        VerifyKey(key_bytes).verify(message.encode("utf-8"), raw_signature)
    except BadSignatureError as exc:
        raise LinkError(
            "BAD_SIGNATURE", "The signature does not match this wallet.", 400
        ) from exc


# ---------------------------------------------------------------------- service
class LinkService:
    """Create codes, report status and bind a wallet after a valid signature.

    ``bot_token`` / ``public_url`` overrides exist for tests; when they are
    ``None`` the values are read from the environment on every call so a
    long-running process picks up a restart-time change without rebuilding.
    An explicit empty ``bot_token`` means "not configured" and refuses every
    code request rather than comparing against an empty header.
    """

    def __init__(
        self,
        store: LinkStore | None = None,
        *,
        bot_token: str | None = None,
        public_url: str | None = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] | None = None,
        code_length: int = CODE_LENGTH,
    ) -> None:
        if not 6 <= int(code_length) <= 8:
            raise ValueError("code_length must be between 6 and 8")
        if int(ttl_seconds) <= 0:
            raise ValueError("ttl_seconds must be greater than zero")
        self.store = store if store is not None else get_store()
        self.code_length = int(code_length)
        self.ttl_seconds = int(ttl_seconds)
        self._bot_token_override = bot_token
        self._public_url_override = public_url
        self._clock = clock or time.time

    # ------------------------------------------------------------- environment
    def now(self) -> int:
        return int(self._clock())

    def bot_token(self) -> str:
        if self._bot_token_override is not None:
            return str(self._bot_token_override).strip()
        return (os.environ.get("NR_BOT_INTERNAL_TOKEN") or "").strip()

    def public_url(self) -> str:
        if self._public_url_override is not None:
            value = str(self._public_url_override)
        else:
            value = os.environ.get("NR_PUBLIC_URL") or ""
        value = value.strip() or DEFAULT_PUBLIC_URL
        return value.rstrip("/")

    def require_bot(self, token: str | None) -> None:
        expected = self.bot_token()
        if not expected:
            raise LinkError(
                "NOT_CONFIGURED",
                "Wallet linking is not configured on this server.",
                503,
            )
        if not token or not hmac.compare_digest(str(token), expected):
            raise LinkError("AUTH", "Invalid bot token.", 401)

    # -------------------------------------------------------------------- codes
    def _new_code(self) -> str:
        return "".join(secrets.choice(CODE_ALPHABET) for _ in range(self.code_length))

    def create_code(self, telegram_user_id: Any) -> dict[str, Any]:
        user_id: int | None = None
        if isinstance(telegram_user_id, int) and not isinstance(telegram_user_id, bool):
            user_id = telegram_user_id
        elif isinstance(telegram_user_id, str):
            text = telegram_user_id.strip()
            if re.fullmatch(r"\d{1,20}", text):
                user_id = int(text)
        if user_id is None or user_id <= 0:
            raise LinkError(
                "VALIDATION", "telegram_user_id must be a positive integer."
            )

        now = self.now()
        expires_at = now + self.ttl_seconds
        for _ in range(12):
            code = self._new_code()
            try:
                record = self.store.create_code(code, user_id, expires_at)
            except sqlite3.IntegrityError:
                continue
            return {
                "code": record.code,
                "url": f"{self.public_url()}/link?code={record.code}",
                "expires_at": int(record.expires_at),
                "expires_in": self.ttl_seconds,
            }
        raise LinkError(
            "UNAVAILABLE", "Could not allocate a link code. Try again.", 503
        )

    def _load_code(self, code: Any) -> LinkCode:
        value = str(code or "").strip().upper()
        if not CODE_RE.match(value):
            raise LinkError("VALIDATION", "A valid link code is required.")
        record = self.store.get_code(value)
        if record is None:
            raise LinkError("NOT_FOUND", "No such link code.", 404)
        return record

    def status(self, code: Any) -> dict[str, Any]:
        record = self._load_code(code)
        wallet = self.store.wallet_for(record.telegram_user_id)
        if wallet is None:
            wallet = self.store.telegram_wallet_for(record.telegram_user_id)
        now = self.now()
        return {
            "linked": wallet is not None,
            "wallet": wallet,
            "expired": record.expired(now),
            "used": record.used,
        }

    def verify(
        self,
        code: Any,
        wallet: Any,
        message: Any,
        signature: Any,
    ) -> dict[str, Any]:
        record = self._load_code(code)
        now = self.now()
        if record.used:
            raise LinkError("CODE_USED", "This link code has already been used.", 409)
        if record.expired(now):
            raise LinkError("CODE_EXPIRED", "This link code has expired.", 410)

        wallet_text = str(wallet or "").strip()
        if not WALLET_RE.match(wallet_text):
            raise LinkError("VALIDATION", "Wallet is not a valid Solana address.")
        _wallet_key(wallet_text)

        parsed_code, parsed_wallet, _issued = parse_message(message)
        if parsed_code != record.code:
            raise LinkError(
                "VALIDATION", "The signed message does not match this link code."
            )
        if parsed_wallet != wallet_text:
            raise LinkError(
                "WALLET_MISMATCH",
                "The signed message does not match this wallet. Nothing was linked.",
            )

        # Verify before consuming so a bad signature never burns the code.
        verify_signature(wallet_text, message, signature)

        if not self.store.consume_code(record.code, now):
            fresh = self.store.get_code(record.code)
            if fresh is not None and fresh.used:
                raise LinkError(
                    "CODE_USED", "This link code has already been used.", 409
                )
            raise LinkError("CODE_EXPIRED", "This link code has expired.", 410)

        self.store.link_wallet(record.telegram_user_id, wallet_text)
        self.store.mirror_telegram_link(record.telegram_user_id, wallet_text)
        return {
            "ok": True,
            "wallet": wallet_text,
            "telegram_user_id": record.telegram_user_id,
            "linked_at": now,
        }


def bot_username_from_env() -> str:
    value = (os.environ.get("NR_TELEGRAM_BOT_USERNAME") or "").strip().lstrip("@")
    return value if _BOT_USERNAME_RE.match(value) else ""


__all__ = [
    "CODE_ALPHABET",
    "CODE_LENGTH",
    "CODE_RE",
    "DEFAULT_PUBLIC_URL",
    "DEFAULT_TTL_SECONDS",
    "LinkError",
    "LinkService",
    "MESSAGE_HEADER",
    "WALLET_RE",
    "base58_decode",
    "base58_encode",
    "bot_username_from_env",
    "build_message",
    "parse_message",
    "verify_signature",
]

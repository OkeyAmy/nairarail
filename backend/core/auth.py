"""Wallet authentication: nonce, Ed25519 verification, opaque bearer tokens.

The wallet signs the exact UTF-8 message returned by ``POST /v1/auth/nonce``.
Signatures from Solana wallets are base58; base64 and hex are accepted too so
tests and scripts are not forced through a wallet.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from typing import Callable

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

from ..config import Config
from .errors import AUTH, VALIDATION, NairaError
from .store import Store
from .timeutil import iso_from_epoch, now_epoch

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {char: index for index, char in enumerate(_B58_ALPHABET)}

PUBLIC_KEY_BYTES = 32
SIGNATURE_BYTES = 64


def b58encode(data: bytes) -> str:
    number = int.from_bytes(data, "big")
    encoded: list[str] = []
    while number:
        number, remainder = divmod(number, 58)
        encoded.append(_B58_ALPHABET[remainder])
    padding = len(data) - len(data.lstrip(b"\x00"))
    return "1" * padding + ("".join(reversed(encoded)) or "")


def b58decode(text: str) -> bytes:
    text = text.strip()
    if not text:
        raise ValueError("empty base58 string")
    number = 0
    for char in text:
        try:
            number = number * 58 + _B58_INDEX[char]
        except KeyError as exc:
            raise ValueError(f"invalid base58 character: {char!r}") from exc
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    padding = len(text) - len(text.lstrip("1"))
    return b"\x00" * padding + body


def is_valid_wallet(wallet: str) -> bool:
    try:
        return len(b58decode(wallet)) == PUBLIC_KEY_BYTES
    except ValueError:
        return False


def validate_wallet(wallet: str, *, field: str = "wallet") -> str:
    candidate = (wallet or "").strip()
    if not is_valid_wallet(candidate):
        raise NairaError(
            VALIDATION,
            f"{field} must be a base58-encoded 32-byte Solana public key",
            detail={"field": field},
        )
    return candidate


def decode_signature(signature: str) -> bytes:
    text = (signature or "").strip()
    if not text:
        raise NairaError(AUTH, "signature is required")
    # Solana wallets use base58.
    try:
        raw = b58decode(text)
        if len(raw) == SIGNATURE_BYTES:
            return raw
    except ValueError:
        pass
    try:
        raw = base64.b64decode(text, validate=True)
        if len(raw) == SIGNATURE_BYTES:
            return raw
    except (ValueError, TypeError):
        pass
    try:
        raw = bytes.fromhex(text)
        if len(raw) == SIGNATURE_BYTES:
            return raw
    except ValueError:
        pass
    raise NairaError(AUTH, "signature must be 64 bytes (base58, base64 or hex)")


def build_message(*, wallet: str, nonce: str, cluster: str, issued_at: int, expires_at: int) -> str:
    return (
        "NairaRail authentication\n"
        f"Wallet: {wallet}\n"
        f"Cluster: {cluster}\n"
        f"Nonce: {nonce}\n"
        f"Issued At: {iso_from_epoch(issued_at)}\n"
        f"Expiration Time: {iso_from_epoch(expires_at)}"
    )


@dataclass(slots=True)
class NonceChallenge:
    nonce: str
    message: str
    expires_at: int
    wallet: str

    def to_dict(self) -> dict[str, object]:
        return {
            "nonce": self.nonce,
            "message": self.message,
            "expires_at": self.expires_at,
        }


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthService:
    """Issues challenges, verifies signatures and manages bearer tokens."""

    def __init__(
        self,
        store: Store,
        config: Config,
        *,
        clock: Callable[[], int] = now_epoch,
    ) -> None:
        self.store = store
        self.config = config
        self.clock = clock

    # ---------------------------------------------------------------- nonces
    def issue_nonce(self, wallet: str) -> NonceChallenge:
        wallet = validate_wallet(wallet)
        issued_at = int(self.clock())
        expires_at = issued_at + int(self.config.nonce_ttl_seconds)
        nonce = secrets.token_urlsafe(24)
        message = build_message(
            wallet=wallet,
            nonce=nonce,
            cluster=self.config.cluster,
            issued_at=issued_at,
            expires_at=expires_at,
        )
        self.store.nonces.create(
            nonce=nonce,
            wallet=wallet,
            message=message,
            expires_at=expires_at,
        )
        return NonceChallenge(
            nonce=nonce, message=message, expires_at=expires_at, wallet=wallet
        )

    def verify(
        self, *, wallet: str, signature: str, nonce: str
    ) -> tuple[str, str]:
        wallet = validate_wallet(wallet)
        challenge = self.store.nonces.get(nonce)
        if challenge is None:
            raise NairaError(AUTH, "unknown nonce")
        if challenge["wallet"] != wallet:
            raise NairaError(AUTH, "nonce does not belong to this wallet")
        if challenge["used"]:
            raise NairaError(AUTH, "nonce has already been used")
        if int(challenge["expires_at"]) <= int(self.clock()):
            raise NairaError(AUTH, "nonce has expired")

        signature_bytes = decode_signature(signature)
        try:
            verify_key = VerifyKey(b58decode(wallet))
            verify_key.verify(challenge["message"].encode("utf-8"), signature_bytes)
        except (BadSignatureError, ValueError):
            raise NairaError(AUTH, "signature does not verify for this wallet") from None

        # Consume last: a bad signature must not burn the challenge.
        if not self.store.nonces.consume(nonce, wallet, int(self.clock())):
            raise NairaError(AUTH, "nonce has already been used or expired")

        token = secrets.token_urlsafe(32)
        expires_at = int(self.clock()) + int(self.config.token_ttl_seconds)
        self.store.tokens.create(
            token_hash=hash_token(token),
            payer=wallet,
            expires_at=expires_at,
        )
        self.store.metrics.incr("auth.tokens_issued")
        return token, wallet

    # ---------------------------------------------------------------- tokens
    def authenticate(self, token: str) -> str:
        if not token:
            raise NairaError(AUTH, "missing bearer token")
        payer = self.store.tokens.get(hash_token(token), int(self.clock()))
        if payer is None:
            raise NairaError(AUTH, "invalid or expired bearer token")
        return payer

    def revoke(self, token: str) -> bool:
        return self.store.tokens.revoke(hash_token(token))


__all__ = [
    "AuthService",
    "NonceChallenge",
    "b58decode",
    "b58encode",
    "build_message",
    "decode_signature",
    "hash_token",
    "is_valid_wallet",
    "validate_wallet",
]

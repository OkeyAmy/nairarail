"""Shared helpers for the B9 wallet link tests (importable via the test dir)."""

from __future__ import annotations

import base64
from dataclasses import dataclass

from nacl.signing import SigningKey

from backend.link.service import base58_encode, build_message

BOT_TOKEN = "test-bot-internal-token"
PUBLIC_URL = "https://rail.test"
BASE_EPOCH = 1_800_000_000
USER_ID = 42424242


class Clock:
    def __init__(self, value: int = BASE_EPOCH) -> None:
        self.value = int(value)

    def __call__(self) -> int:
        return self.value

    def advance(self, seconds: int) -> int:
        self.value += int(seconds)
        return self.value


@dataclass
class Keypair:
    signing_key: SigningKey
    wallet: str

    def sign(self, message: str) -> bytes:
        return self.signing_key.sign(message.encode("utf-8")).signature

    def signature(self, message: str, *, encoding: str = "base64") -> str:
        raw = self.sign(message)
        if encoding == "base58":
            return base58_encode(raw)
        return base64.b64encode(raw).decode("ascii")


def new_keypair() -> Keypair:
    signing_key = SigningKey.generate()
    return Keypair(
        signing_key=signing_key,
        wallet=base58_encode(bytes(signing_key.verify_key)),
    )


def create_code(client, headers, user_id: int = USER_ID) -> dict:
    response = client.post(
        "/v1/link/code", json={"telegram_user_id": user_id}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def link_message(
    code: str, wallet: str, issued: str = "2026-01-01T00:00:00.000Z"
) -> str:
    return build_message(code, wallet, issued)


def verify_payload(
    code: str,
    keypair: Keypair,
    *,
    issued: str = "2026-01-01T00:00:00.000Z",
    encoding: str = "base64",
) -> dict:
    message = link_message(code, keypair.wallet, issued)
    return {
        "code": code,
        "wallet": keypair.wallet,
        "message": message,
        "signature": keypair.signature(message, encoding=encoding),
    }


__all__ = [
    "BASE_EPOCH",
    "BOT_TOKEN",
    "Clock",
    "Keypair",
    "PUBLIC_URL",
    "USER_ID",
    "create_code",
    "link_message",
    "new_keypair",
    "verify_payload",
]

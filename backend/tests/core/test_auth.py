"""Nonce, Ed25519 verification and bearer token lifetime."""

from __future__ import annotations

import time

import pytest
from nacl.signing import SigningKey

from backend.config import Config
from backend.core.auth import (
    AuthService,
    b58decode,
    b58encode,
    hash_token,
    is_valid_wallet,
    validate_wallet,
)
from backend.core.errors import NairaError
from backend.core.store import Store


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / "auth.db")
    yield instance
    instance.close()


def _wallet(signing_key: SigningKey) -> str:
    return b58encode(bytes(signing_key.verify_key))


def _sign(signing_key: SigningKey, message: str) -> str:
    return b58encode(signing_key.sign(message.encode()).signature)


def test_base58_roundtrip_and_wallet_validation():
    raw = bytes(range(32))
    encoded = b58encode(raw)
    assert b58decode(encoded) == raw
    assert is_valid_wallet(encoded) is True
    assert is_valid_wallet("not-a-wallet") is False
    assert is_valid_wallet(b58encode(b"short")) is False

    assert validate_wallet(encoded) == encoded
    with pytest.raises(NairaError) as excinfo:
        validate_wallet("0OIl")
    assert excinfo.value.code == "VALIDATION"


def test_nonce_verify_and_bearer(store: Store):
    config = Config(db=store.path)
    auth = AuthService(store, config)
    signing_key = SigningKey.generate()
    wallet = _wallet(signing_key)

    challenge = auth.issue_nonce(wallet)
    assert challenge.wallet == wallet
    assert challenge.nonce in challenge.message
    assert challenge.expires_at > int(time.time())

    token, payer = auth.verify(
        wallet=wallet,
        signature=_sign(signing_key, challenge.message),
        nonce=challenge.nonce,
    )
    assert payer == wallet
    assert token
    assert auth.authenticate(token) == wallet
    assert store.tokens.get(hash_token(token), int(time.time())) == wallet


def test_nonce_is_single_use(store: Store):
    config = Config(db=store.path)
    auth = AuthService(store, config)
    signing_key = SigningKey.generate()
    wallet = _wallet(signing_key)
    challenge = auth.issue_nonce(wallet)
    signature = _sign(signing_key, challenge.message)
    auth.verify(wallet=wallet, signature=signature, nonce=challenge.nonce)

    with pytest.raises(NairaError) as excinfo:
        auth.verify(wallet=wallet, signature=signature, nonce=challenge.nonce)
    assert excinfo.value.code == "AUTH"


def test_bad_signature_does_not_consume_nonce(store: Store):
    config = Config(db=store.path)
    auth = AuthService(store, config)
    signing_key = SigningKey.generate()
    wallet = _wallet(signing_key)
    challenge = auth.issue_nonce(wallet)

    with pytest.raises(NairaError) as excinfo:
        auth.verify(
            wallet=wallet,
            signature=_sign(signing_key, "different message"),
            nonce=challenge.nonce,
        )
    assert excinfo.value.code == "AUTH"

    # The same nonce still works with a valid signature.
    auth.verify(
        wallet=wallet,
        signature=_sign(signing_key, challenge.message),
        nonce=challenge.nonce,
    )


def test_nonce_bound_to_wallet(store: Store):
    config = Config(db=store.path)
    auth = AuthService(store, config)
    signing_key = SigningKey.generate()
    other_key = SigningKey.generate()
    wallet = _wallet(signing_key)
    challenge = auth.issue_nonce(wallet)

    with pytest.raises(NairaError) as excinfo:
        auth.verify(
            wallet=_wallet(other_key),
            signature=_sign(signing_key, challenge.message),
            nonce=challenge.nonce,
        )
    assert excinfo.value.code == "AUTH"


def test_nonce_and_token_expiry(store: Store):
    config = Config(db=store.path, nonce_ttl_seconds=10, token_ttl_seconds=10)
    now = [1_000]
    auth = AuthService(store, config, clock=lambda: now[0])
    signing_key = SigningKey.generate()
    wallet = _wallet(signing_key)

    challenge = auth.issue_nonce(wallet)
    now[0] = 1_011
    with pytest.raises(NairaError) as excinfo:
        auth.verify(
            wallet=wallet,
            signature=_sign(signing_key, challenge.message),
            nonce=challenge.nonce,
        )
    assert excinfo.value.code == "AUTH"

    now[0] = 1_000
    challenge = auth.issue_nonce(wallet)
    token, _ = auth.verify(
        wallet=wallet,
        signature=_sign(signing_key, challenge.message),
        nonce=challenge.nonce,
    )
    assert auth.authenticate(token) == wallet
    now[0] = 1_011
    with pytest.raises(NairaError):
        auth.authenticate(token)


def test_unknown_nonce_and_token_are_auth_errors(store: Store):
    config = Config(db=store.path)
    auth = AuthService(store, config)
    with pytest.raises(NairaError) as excinfo:
        auth.verify(wallet=b58encode(bytes(range(32))), signature="x", nonce="missing")
    assert excinfo.value.code == "AUTH"
    with pytest.raises(NairaError):
        auth.authenticate("never-issued")

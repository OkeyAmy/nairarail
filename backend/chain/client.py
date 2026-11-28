"""Typed Python client for the NairaRail chain adapter (`backend/chain/chaind.mjs`).

The adapter is the only component that holds the desk key. This client speaks
JSON over localhost, validates inputs before they leave the process, and turns
every non-2xx response into a typed :class:`ChainError`.

Amounts are integer base units (6 decimals) on the wire. The client accepts an
``int`` or a digit string and normalises amounts to ``int`` where it returns
them.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

import httpx

DEFAULT_PORT = 8791
DEFAULT_TIMEOUT = 90.0

# Error codes the adapter can return. They are a subset of the backend error
# vocabulary in backend/INTERFACE.md plus SIGNING_REFUSED, which is the
# adapter's own refusal to co-sign a transaction that is not a fill.
CODE_VALIDATION = "VALIDATION"
CODE_NOT_FOUND = "NOT_FOUND"
CODE_INSUFFICIENT_USDC = "INSUFFICIENT_USDC"
CODE_DESK_INVENTORY = "DESK_INVENTORY"
CODE_CHAIN_ERROR = "CHAIN_ERROR"
CODE_SIMULATION_FAILED = "SIMULATION_FAILED"
CODE_UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
CODE_SIGNING_REFUSED = "SIGNING_REFUSED"
CODE_VAULT_NOT_CONFIGURED = "VAULT_NOT_CONFIGURED"

KNOWN_CODES = frozenset(
    {
        CODE_VALIDATION,
        CODE_NOT_FOUND,
        CODE_INSUFFICIENT_USDC,
        CODE_DESK_INVENTORY,
        CODE_CHAIN_ERROR,
        CODE_SIMULATION_FAILED,
        CODE_UNKNOWN_OUTCOME,
        CODE_SIGNING_REFUSED,
        CODE_VAULT_NOT_CONFIGURED,
    }
)

# A payout in these states must never be retried automatically.
NON_RETRYABLE_CODES = frozenset({CODE_UNKNOWN_OUTCOME, CODE_SIGNING_REFUSED})


class ChainError(Exception):
    """A typed chain-adapter failure."""

    def __init__(
        self,
        code: str,
        message: str,
        detail: Any = None,
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail
        self.status = status

    @property
    def retryable(self) -> bool:
        return self.code not in NON_RETRYABLE_CODES

    @property
    def txid(self) -> str | None:
        """The transaction id, when the adapter reported one (e.g. UNKNOWN_OUTCOME)."""
        if isinstance(self.detail, dict):
            value = self.detail.get("txid")
            return value if isinstance(value, str) else None
        return None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "code": self.code, "message": self.message}
        if self.txid:
            out["txid"] = self.txid
        if self.detail is not None:
            out["detail"] = self.detail
        return out

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"ChainError(code={self.code!r}, message={self.message!r})"


class ChainTransportError(ChainError):
    """The adapter could not be reached, or answered with unparseable bytes."""


class ChainResponseError(ChainError):
    """The adapter answered, but with an error envelope."""


def _base_url(base_url: str | None) -> str:
    if base_url:
        return base_url.rstrip("/")
    env_url = os.environ.get("NR_CHAIN_URL")
    if env_url:
        return env_url.rstrip("/")
    port = os.environ.get("NR_CHAIN_PORT", str(DEFAULT_PORT))
    return f"http://127.0.0.1:{port}"


def _mode(value: Any) -> str | None:
    """Validate an agent mode. ``None`` lets the adapter use its default."""
    if value is None:
        return None
    if value not in ("payer", "vault"):
        raise ChainError(CODE_VALIDATION, 'mode must be "payer" or "vault"')
    return value


def _amount(value: Any, field: str) -> int:
    """Normalise a base-unit amount to int. Rejects floats, bools, negatives."""
    if isinstance(value, bool):
        raise ChainError(CODE_VALIDATION, f"{field} must be an integer amount, not a bool")
    if isinstance(value, int):
        amount = value
    elif isinstance(value, str) and value.isdigit():
        amount = int(value)
    else:
        raise ChainError(
            CODE_VALIDATION,
            f"{field} must be a non-negative integer in base units (int or digit string)",
        )
    if amount < 0:
        raise ChainError(CODE_VALIDATION, f"{field} must be >= 0")
    return amount


def _pubkey(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ChainError(CODE_VALIDATION, f"{field} must be a base58 public key string")
    if not 32 <= len(value) <= 44:
        raise ChainError(CODE_VALIDATION, f"{field} is not a base58 public key")
    alphabet = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
    if any(ch not in alphabet for ch in value):
        raise ChainError(CODE_VALIDATION, f"{field} is not a base58 public key")
    return value


def _signature(value: Any, field: str = "txid") -> str:
    """A transaction signature is base58 of 64 bytes: 64-88 characters."""
    if not isinstance(value, str) or not 64 <= len(value) <= 88:
        raise ChainError(CODE_VALIDATION, f"{field} is not a base58 signature")
    alphabet = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
    if any(ch not in alphabet for ch in value):
        raise ChainError(CODE_VALIDATION, f"{field} is not a base58 signature")
    return value


def _as_int(value: Any) -> Any:
    """Convert digit strings to int, recursively for dicts/lists; leave the rest."""
    if isinstance(value, str) and value.isdigit():
        return int(value)
    if isinstance(value, dict):
        return {k: _as_int(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_as_int(v) for v in value]
    return value


class ChainClient:
    """HTTP client for the chain adapter.

    ``client`` accepts an ``httpx.Client`` (tests inject a mock transport).
    """

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = _base_url(base_url)
        if timeout is None:
            timeout = float(os.environ.get("NR_CHAIN_TIMEOUT", DEFAULT_TIMEOUT))
        self.timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            headers={"accept": "application/json"},
        )

    # -------------------------------------------------------------- transport

    def _request(self, method: str, path: str, *, json: Any = None, params: Any = None) -> dict:
        try:
            response = self._client.request(method, path, json=json, params=params)
        except httpx.TimeoutException as exc:
            raise ChainTransportError(
                "CHAIN_TIMEOUT",
                "chain adapter did not answer in time",
                {"path": path, "timeout_s": self.timeout},
            ) from exc
        except httpx.HTTPError as exc:
            raise ChainTransportError(
                CODE_CHAIN_ERROR,
                "chain adapter is unreachable",
                {"path": path, "error": str(exc)},
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise ChainTransportError(
                CODE_CHAIN_ERROR,
                "chain adapter returned a non-JSON body",
                {"path": path, "status": response.status_code},
            ) from exc

        if not isinstance(body, dict):
            raise ChainTransportError(
                CODE_CHAIN_ERROR,
                "chain adapter returned an unexpected body",
                {"path": path, "status": response.status_code},
            )

        if response.status_code >= 400 or body.get("ok") is False:
            code = body.get("code") if body.get("code") in KNOWN_CODES else CODE_CHAIN_ERROR
            detail = body.get("detail")
            if isinstance(detail, dict):
                detail = dict(detail)
            else:
                detail = {} if detail is None else detail
            # A post-submit failure is returned with HTTP 200 but still carries
            # the txid the caller must keep to mark the payout unknown.
            if isinstance(detail, dict):
                for key in ("txid", "slot", "status"):
                    if key in body and key not in detail:
                        detail[key] = body[key]
            raise ChainResponseError(
                code,
                str(body.get("message") or f"chain adapter returned HTTP {response.status_code}"),
                detail,
                response.status_code,
            )
        return body

    # ------------------------------------------------------------------- calls

    def health(self) -> dict:
        """Liveness + configuration of the adapter. No RPC call."""
        return self._request("GET", "/health")

    def balances(self, wallet: str) -> dict:
        """USDC / cNGN / SOL for a wallet, in base units / lamports."""
        body = self._request("GET", "/balances", params={"wallet": _pubkey(wallet, "wallet")})
        return {
            "wallet": body.get("wallet", wallet),
            "usdc": _as_int(body.get("usdc", "0")),
            "cngn": _as_int(body.get("cngn", "0")),
            "sol": _as_int(body.get("sol", "0")),
            "sol_ui": body.get("sol_ui"),
            "decimals": body.get("decimals", 6),
            "cluster": body.get("cluster"),
        }

    def build_fill(
        self,
        payer: str,
        desk: str,
        recipient: str,
        usdc: int,
        cngn: int,
        rate_micro: int,
        nonce: str,
        *,
        mode: str | None = None,
        vault: Mapping[str, Any] | None = None,
    ) -> dict:
        """Build the unsigned atomic fill. Returns the adapter envelope.

        ``mode="vault"`` builds the mandate ``execute_spl`` fill: the agent signs
        and the payer does not. ``mode=None`` uses the adapter's ``NR_AGENT_MODE``.
        """
        payload = {
            "payer": _pubkey(payer, "payer"),
            "desk": _pubkey(desk, "desk"),
            "recipient": _pubkey(recipient, "recipient"),
            "usdc": _amount(usdc, "usdc"),
            "cngn": _amount(cngn, "cngn"),
            "rate_micro": _amount(rate_micro, "rate_micro"),
            "nonce": str(nonce),
        }
        if not payload["usdc"] or not payload["cngn"] or not payload["rate_micro"]:
            raise ChainError(CODE_VALIDATION, "usdc, cngn and rate_micro must be > 0")
        resolved = _mode(mode)
        if resolved is not None:
            payload["mode"] = resolved
        if vault is not None:
            payload["vault"] = dict(vault)
        body = self._request("POST", "/build-fill", json=payload)
        body["legs"] = body.get("legs", [])
        return body

    def build_vault_setup(
        self,
        owner: str,
        destination: str,
        *,
        per_tx_max_usdc: int = 5_000_000,
        window_cap_usdc: int = 10_000_000,
        approval_threshold_usdc: int = 0,
    ) -> dict:
        return self._request(
            "POST",
            "/build-vault-setup",
            json={
                "owner": _pubkey(owner, "owner"),
                "destination": _pubkey(destination, "destination"),
                "per_tx_max_usdc": _amount(per_tx_max_usdc, "per_tx_max_usdc"),
                "window_cap_usdc": _amount(window_cap_usdc, "window_cap_usdc"),
                "approval_threshold_usdc": _amount(
                    approval_threshold_usdc, "approval_threshold_usdc"
                ),
            },
        )

    def attest_vault(self, mandate: str, code_hash: str | None = None) -> dict:
        payload: dict[str, Any] = {"mandate": _pubkey(mandate, "mandate")}
        if code_hash:
            payload["code_hash"] = code_hash
        return self._request("POST", "/attest-vault", json=payload)

    def build_vault_deposit(self, owner: str, amount: int) -> dict:
        return self._request(
            "POST",
            "/build-vault-deposit",
            json={
                "owner": _pubkey(owner, "owner"),
                "amount": _amount(amount, "amount"),
            },
        )

    def submit_fill(
        self,
        tx_base64: str,
        sign_payer: bool = False,
        *,
        last_valid_block_height: int | None = None,
        mode: str | None = None,
    ) -> dict:
        """Co-sign and submit a built fill.

        In vault mode the adapter signs with the mandate agent and the desk; the
        payer never signs. Raises :class:`ChainResponseError` with
        ``code == UNKNOWN_OUTCOME`` when confirmation timed out. That outcome
        must never be retried blindly.
        """
        if not isinstance(tx_base64, str) or not tx_base64:
            raise ChainError(CODE_VALIDATION, "tx_base64 is required")
        payload: dict[str, Any] = {"tx_base64": tx_base64, "sign_payer": bool(sign_payer)}
        if last_valid_block_height is not None:
            payload["last_valid_block_height"] = _amount(
                last_valid_block_height, "last_valid_block_height"
            )
        resolved = _mode(mode)
        if resolved is not None:
            payload["mode"] = resolved
        body = self._request("POST", "/submit-fill", json=payload)
        for leg in body.get("legs") or []:
            if "amount" in leg:
                leg["amount_int"] = _as_int(leg["amount"])
        return body

    def verify_receipt(self, txid: str, memo_hash: str | None = None) -> dict:
        """Re-read a confirmed transaction and verify memo + both legs."""
        txid = _signature(txid, "txid")
        payload: dict[str, Any] = {"txid": txid}
        if memo_hash is not None:
            payload["memo_hash"] = str(memo_hash)
        return self._request("POST", "/verify-receipt", json=payload)

    # ------------------------------------------------------------ lifecycle

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "ChainClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

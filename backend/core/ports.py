"""Ports to the desk (B2) and the chain service (B2).

The API only knows these protocols. The default adapters import
``backend.desk.service`` and ``backend.chain.client`` lazily, so B1 tests run
with fakes and a missing B2 becomes a typed ``503 CHAIN_UNAVAILABLE`` instead of
an import crash at startup.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

import httpx

from ..config import Config
from .errors import (
    CHAIN_ERROR,
    CHAIN_UNAVAILABLE,
    DESK_INVENTORY,
    DESK_PAUSED,
    ERROR_CODES,
    INSUFFICIENT_USDC,
    NairaError,
    UNKNOWN_OUTCOME,
)
from .models import Quote


@runtime_checkable
class DeskPort(Protocol):
    def quote(self, amount_in_usdc: int) -> Mapping[str, Any]:
        """Return a firm quote: rate, spread, amount out, min out, expiry, desk."""

    def build(self, payer: str, recipient: str, quote: Quote) -> Mapping[str, Any]:
        """Build the unsigned atomic transaction for ``quote``."""

    def submit(self, signed_tx: str) -> Mapping[str, Any]:
        """Co-sign and submit a payer-signed transaction."""

    def state(self) -> Mapping[str, Any]:
        """Inventory, rate, spread, max size and paused flag."""

    def balances(self, wallet: str) -> Mapping[str, Any]:
        """USDC and cNGN balances for a wallet."""


@runtime_checkable
class ChainPort(Protocol):
    def balances(self, wallet: str) -> Mapping[str, Any]:
        ...

    def build_fill(
        self,
        *,
        payer: str,
        desk: str,
        recipient: str,
        usdc: int,
        cngn: int,
        rate_micro: int,
        nonce: int | str,
    ) -> Mapping[str, Any]:
        ...

    def submit_fill(
        self, tx_base64: str, *, sign_payer: bool = False
    ) -> Mapping[str, Any]:
        ...

    def verify_receipt(self, txid: str, memo_hash: str) -> Mapping[str, Any]:
        ...

    def health(self) -> Mapping[str, Any]:
        ...


def _unavailable(component: str, reason: str | None = None) -> NairaError:
    return NairaError(
        CHAIN_UNAVAILABLE,
        f"{component} is unavailable",
        detail={"component": component, "reason": reason or "not configured"},
    )


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    for attr in ("to_dict", "as_dict"):
        method = getattr(value, attr, None)
        if callable(method):
            result = method()
            if isinstance(result, Mapping):
                return result
    if hasattr(value, "__dict__"):
        return dict(vars(value))
    raise NairaError(
        CHAIN_ERROR,
        f"port returned an unsupported value: {type(value).__name__}",
    )


def _run(value: Any) -> Any:
    """Let a B2 adapter be sync or async without leaking a coroutine."""

    if inspect.isawaitable(value):
        return asyncio.run(value)
    return value


def _wrap(component: str, exc: BaseException) -> NairaError:
    if isinstance(exc, NairaError):
        return exc
    code = getattr(exc, "code", None)
    message = str(getattr(exc, "message", "") or exc)
    if isinstance(code, str) and code in ERROR_CODES:
        return NairaError(code, message or f"{component} refused the request")
    return NairaError(
        CHAIN_ERROR,
        f"{component} failed",
        detail={"component": component, "reason": type(exc).__name__},
    )


def _invoke(fn: Any, values: Mapping[str, Any], positional: Sequence[Any]) -> Any:
    """Call ``fn`` by keyword when its signature fits, positionally otherwise."""

    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*positional)

    parameters = signature.parameters
    kwargs: dict[str, Any] = {}
    for name in parameters:
        if name in values:
            kwargs[name] = values[name]

    has_varargs = any(
        p.kind is inspect.Parameter.VAR_POSITIONAL for p in parameters.values()
    )
    required = [
        p
        for p in parameters.values()
        if p.default is p.empty
        and p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    ]
    if not has_varargs and all(p.name in kwargs for p in required):
        return fn(**kwargs)
    return fn(*positional)


def _pick_callable(module: Any, names: Sequence[str]) -> Any:
    for name in names:
        candidate = getattr(module, name, None)
        if callable(candidate):
            return candidate
    return None


def _quote_payload(quote: Any) -> dict[str, Any]:
    """B2's ``DeskService.build`` requires a Mapping with epoch aliases."""

    payload = dict(_as_mapping(quote))
    if "quote_id" not in payload and "id" in payload:
        payload["quote_id"] = payload["id"]
    if "expires_at_epoch" not in payload and "expires_at" in payload:
        payload["expires_at_epoch"] = payload["expires_at"]
    return payload


def _chain_client(config: Config) -> Any:
    """Build B2's ``ChainClient`` without importing it at module load."""

    try:
        module = importlib.import_module("backend.chain.client")
    except Exception:
        return None
    client_class = getattr(module, "ChainClient", None)
    if not isinstance(client_class, type):
        return None
    try:
        return client_class(base_url=config.chain_url)
    except TypeError:
        try:
            return client_class()
        except Exception:
            return None


def _instantiate_desk(cls: type, config: Config) -> Any:
    """Instantiate B2's ``DeskService(chain, config)`` or a simpler variant."""

    if cls.__name__ == "DeskService":
        chain_client = _chain_client(config)
        attempts: list[tuple[Any, ...]] = []
        if chain_client is not None:
            attempts.extend([(chain_client, config), (chain_client,)])
        attempts.append((config,))
        for args in attempts:
            try:
                return cls(*args)
            except TypeError:
                continue
            except Exception:
                return None
        return None

    for args in ((config,), ()):
        try:
            return cls(*args)
        except TypeError:
            continue
        except Exception:
            return None
    return None


class LazyDeskPort:
    """Adapter around ``backend.desk.service``.

    Contract functions: ``quote``, ``build``, ``submit``, ``state``. A few common
    aliases and an exported service object are tolerated so the two agents can
    integrate without a shared import dance.
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self._module: Any = None
        self._object: Any = None
        self._chain = LazyChainPort(config)

    # -- loading -----------------------------------------------------------
    def _load(self) -> Any:
        if self._object is not None:
            return self._object
        if self._module is None:
            try:
                self._module = importlib.import_module("backend.desk.service")
            except Exception as exc:  # ImportError or a broken module
                raise _unavailable("desk", type(exc).__name__) from None
        for attr in ("desk", "service", "DESK", "desk_service"):
            candidate = getattr(self._module, attr, None)
            if candidate is not None and not inspect.ismodule(candidate):
                self._object = candidate
                return self._object
        self._object = self._module
        return self._module

    def _function(self, names: Sequence[str]) -> Any:
        source = self._load()
        fn = _pick_callable(source, names)
        if fn is None and source is self._module:
            for class_name in ("DeskService", "Desk", "Service"):
                cls = getattr(source, class_name, None)
                if isinstance(cls, type):
                    instance = _instantiate_desk(cls, self.config)
                    if instance is None:
                        continue
                    self._object = instance
                    fn = _pick_callable(instance, names)
                    if fn is not None:
                        break
        if fn is None:
            raise _unavailable("desk", f"missing callable {names[0]}")
        return fn

    def _call(
        self, names: Sequence[str], values: Mapping[str, Any], positional: Sequence[Any]
    ) -> Mapping[str, Any]:
        fn = self._function(names)
        try:
            return _as_mapping(_run(_invoke(fn, values, positional)))
        except BaseException as exc:  # noqa: BLE001 - normalized below
            raise _wrap("desk", exc) from None

    # -- protocol ----------------------------------------------------------
    def quote(self, amount_in_usdc: int) -> Mapping[str, Any]:
        return self._call(
            ("quote", "quote_payout", "get_quote"),
            {"amount_in_usdc": amount_in_usdc, "amount_in": amount_in_usdc},
            (amount_in_usdc,),
        )

    def build(
        self,
        payer: str,
        recipient: str,
        quote: Quote,
        *,
        mode: str | None = None,
        vault: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        payload = _quote_payload(quote)
        values: dict[str, Any] = {
            "payer": payer,
            "recipient": recipient,
            "quote": payload,
            "desk": self.config.desk_wallet,
        }
        if mode is not None:
            values["mode"] = mode
        if vault is not None:
            values["vault"] = dict(vault)
        return self._call(
            ("build", "build_fill", "build_payout"),
            values,
            (payer, recipient, payload),
        )

    def submit(
        self, signed_tx: str, *, mode: str | None = None
    ) -> Mapping[str, Any]:
        values: dict[str, Any] = {
            "signed_tx": signed_tx,
            "tx_base64": signed_tx,
            "tx": signed_tx,
        }
        if mode is not None:
            values["mode"] = mode
        return self._call(
            ("submit", "submit_fill", "submit_payout"),
            values,
            (signed_tx,),
        )

    def state(self) -> Mapping[str, Any]:
        return self._call(
            ("state", "desk_state", "get_state"), {}, ()
        )

    def balances(self, wallet: str) -> Mapping[str, Any]:
        source = self._load()
        fn = _pick_callable(source, ("balances", "get_balances"))
        if fn is None:
            return self._chain.balances(wallet)
        return self._call(
            ("balances", "get_balances"),
            {"wallet": wallet, "address": wallet},
            (wallet,),
        )


class LazyChainPort:
    """Adapter around ``backend.chain.client`` with an HTTP fallback.

    If the Python client is absent, the chain service itself may still be
    running at ``NR_CHAIN_URL``; in that case the adapter speaks the documented
    HTTP contract directly. A missing client *and* a down service both surface
    as typed errors, never as a traceback.
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self._module: Any = None
        self._client_instance: Any = None

    def _load(self) -> Any:
        if self._module is None:
            try:
                self._module = importlib.import_module("backend.chain.client")
            except Exception as exc:
                raise _unavailable("chain", type(exc).__name__) from None
        return self._module

    def _call(self, names: Sequence[str], values: Mapping[str, Any], positional: Sequence[Any]) -> Mapping[str, Any]:
        module = self._load()
        fn = _pick_callable(module, names)
        if fn is None:
            for attr in ("client", "chain", "service"):
                obj = getattr(module, attr, None)
                if obj is not None and not inspect.ismodule(obj):
                    fn = _pick_callable(obj, names)
                    if fn is not None:
                        break
        if fn is None:
            client_class = getattr(module, "ChainClient", None)
            if isinstance(client_class, type):
                if self._client_instance is None:
                    self._client_instance = _chain_client(self.config)
                if self._client_instance is not None:
                    fn = _pick_callable(self._client_instance, names)
        if fn is None:
            raise _unavailable("chain", f"missing callable {names[0]}")
        try:
            return _as_mapping(_run(_invoke(fn, values, positional)))
        except BaseException as exc:  # noqa: BLE001
            raise _wrap("chain", exc) from None

    # -- HTTP fallback ------------------------------------------------------
    def _http(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        url = self.config.chain_url.rstrip("/") + path
        try:
            with httpx.Client(timeout=20.0) as client:
                response = client.request(method, url, params=params, json=body)
        except httpx.HTTPError as exc:
            raise NairaError(
                CHAIN_ERROR,
                "chain service is unreachable",
                detail={"component": "chain", "reason": type(exc).__name__},
            ) from None
        try:
            payload = response.json()
        except ValueError:
            payload = {"message": response.text[:300]}
        if response.status_code >= 400:
            message = str(payload.get("message") or "chain request failed")
            code = payload.get("code")
            if not isinstance(code, str) or code not in ERROR_CODES:
                code = CHAIN_ERROR
            raise NairaError(
                code,
                message,
                detail={
                    "component": "chain",
                    "status": response.status_code,
                    "chain_detail": payload.get("detail"),
                },
            )
        if not isinstance(payload, Mapping):
            raise NairaError(CHAIN_ERROR, "chain returned a non-object response")
        return payload

    # -- protocol ----------------------------------------------------------
    def balances(self, wallet: str) -> Mapping[str, Any]:
        self._load()
        try:
            return self._call(
                ("balances", "get_balances"),
                {"wallet": wallet, "address": wallet},
                (wallet,),
            )
        except NairaError as exc:
            if exc.code != CHAIN_UNAVAILABLE:
                raise
        return self._http("GET", "/balances", params={"wallet": wallet})

    def build_fill(
        self,
        *,
        payer: str,
        desk: str,
        recipient: str,
        usdc: int,
        cngn: int,
        rate_micro: int,
        nonce: int | str,
    ) -> Mapping[str, Any]:
        values = {
            "payer": payer,
            "desk": desk,
            "recipient": recipient,
            "usdc": usdc,
            "cngn": cngn,
            "rate_micro": rate_micro,
            "nonce": nonce,
        }
        positional = (payer, desk, recipient, usdc, cngn, rate_micro, nonce)
        self._load()
        try:
            return self._call(("build_fill", "buildFill", "build"), values, positional)
        except NairaError as exc:
            if exc.code != CHAIN_UNAVAILABLE:
                raise
        return self._http("POST", "/build-fill", body=values)

    def submit_fill(
        self, tx_base64: str, *, sign_payer: bool = False
    ) -> Mapping[str, Any]:
        values = {
            "tx_base64": tx_base64,
            "tx": tx_base64,
            "sign_payer": sign_payer,
        }
        self._load()
        try:
            return self._call(
                ("submit_fill", "submitFill", "submit_fill_tx"),
                values,
                (tx_base64, sign_payer),
            )
        except NairaError as exc:
            if exc.code != CHAIN_UNAVAILABLE:
                raise
        return self._http(
            "POST", "/submit-fill", body={"tx_base64": tx_base64, "sign_payer": sign_payer}
        )

    def verify_receipt(self, txid: str, memo_hash: str) -> Mapping[str, Any]:
        values = {"txid": txid, "memo_hash": memo_hash}
        self._load()
        try:
            return self._call(
                ("verify_receipt", "verifyReceipt"),
                values,
                (txid, memo_hash),
            )
        except NairaError as exc:
            if exc.code != CHAIN_UNAVAILABLE:
                raise
        return self._http("POST", "/verify-receipt", body=values)

    def build_vault_setup(
        self,
        owner: str,
        destination: str,
        *,
        per_tx_max_usdc: int = 5_000_000,
        window_cap_usdc: int = 10_000_000,
        approval_threshold_usdc: int = 0,
    ) -> Mapping[str, Any]:
        values = {
            "owner": owner,
            "destination": destination,
            "per_tx_max_usdc": per_tx_max_usdc,
            "window_cap_usdc": window_cap_usdc,
            "approval_threshold_usdc": approval_threshold_usdc,
        }
        self._load()
        try:
            return self._call(("build_vault_setup",), values, ())
        except NairaError as exc:
            if exc.code != CHAIN_UNAVAILABLE:
                raise
        return self._http("POST", "/build-vault-setup", body=values)

    def attest_vault(self, mandate: str, code_hash: str | None = None) -> Mapping[str, Any]:
        values: dict[str, Any] = {"mandate": mandate}
        if code_hash:
            values["code_hash"] = code_hash
        self._load()
        try:
            return self._call(("attest_vault",), values, ())
        except NairaError as exc:
            if exc.code != CHAIN_UNAVAILABLE:
                raise
        return self._http("POST", "/attest-vault", body=values)

    def build_vault_deposit(self, owner: str, amount: int) -> Mapping[str, Any]:
        values = {"owner": owner, "amount": amount}
        self._load()
        try:
            return self._call(("build_vault_deposit",), values, ())
        except NairaError as exc:
            if exc.code != CHAIN_UNAVAILABLE:
                raise
        return self._http("POST", "/build-vault-deposit", body=values)

    def health(self) -> Mapping[str, Any]:
        self._load()
        try:
            return self._call(("health", "status"), {}, ())
        except NairaError as exc:
            if exc.code != CHAIN_UNAVAILABLE:
                raise
        return self._http("GET", "/health")


def default_desk_port(config: Config) -> DeskPort:
    return LazyDeskPort(config)


def default_chain_port(config: Config) -> ChainPort:
    return LazyChainPort(config)


__all__ = [
    "ChainPort",
    "DESK_INVENTORY",
    "DESK_PAUSED",
    "DeskPort",
    "INSUFFICIENT_USDC",
    "LazyChainPort",
    "LazyDeskPort",
    "UNKNOWN_OUTCOME",
    "default_chain_port",
    "default_desk_port",
]

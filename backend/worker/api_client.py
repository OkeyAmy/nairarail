"""HTTP adapters for the worker.

The worker talks to the services over the contract in ``backend/INTERFACE.md``
rather than importing B1/B2 internals. That means it runs against the real API
and, in tests, against fakes with the same methods.

``ApiBackend`` implements the store and desk ports; ``ChainClient`` implements the
read-only chain port. ``build_backend`` wires both from the environment.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Mapping, Sequence

from .models import (
    PayoutView,
    QuoteView,
    RuleView,
    coerce_list,
    parse_dt,
)
from .ports import BackendError

log = logging.getLogger("nairarail.worker.api")

DEFAULT_API = "http://127.0.0.1:8790"
DEFAULT_CHAIN = "http://127.0.0.1:8791"


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _unwrap(payload: Any, *keys: str) -> Mapping[str, Any]:
    """Accept both ``{...}`` and ``{"quote": {...}}`` shapes."""
    if isinstance(payload, Mapping):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, Mapping):
                return value
        return payload
    raise BackendError("VALIDATION", f"expected an object, got {type(payload).__name__}")


class _HttpBase:
    def __init__(
        self,
        base_url: str,
        *,
        payer: str | None = None,
        dev_mode: bool = True,
        token: str | None = None,
        timeout: float = 15.0,
        client: Any = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.payer = payer
        self.dev_mode = dev_mode
        self.token = token or os.environ.get("NR_WORKER_TOKEN")
        self.timeout = timeout
        self._client = client

    # -- plumbing ---------------------------------------------------------
    def _headers(self, payer: str | None = None) -> dict[str, str]:
        headers = {"accept": "application/json"}
        if self.token:
            headers["authorization"] = f"Bearer {self.token}"
        payer = payer or self.payer
        if self.dev_mode and payer:
            headers["x-dev-payer"] = payer
        return headers

    @property
    def client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(base_url=self.base_url, timeout=self.timeout)
        return self._client

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        payer: str | None = None,
    ) -> Any:
        try:
            response = self.client.request(
                method,
                path,
                json=dict(json_body) if json_body is not None else None,
                params=dict(params) if params else None,
                headers=self._headers(payer),
            )
        except Exception as exc:  # httpx.TransportError without importing httpx
            raise BackendError(
                "NETWORK",
                f"{method} {self.base_url}{path} failed: {exc}",
                retryable=True,
            ) from exc

        status = int(getattr(response, "status_code", 0))
        try:
            payload = response.json()
        except Exception:
            payload = {"message": getattr(response, "text", "")[:500]}

        if status >= 400:
            body = payload if isinstance(payload, Mapping) else {}
            code = str(body.get("code") or f"HTTP_{status}")
            message = str(body.get("message") or body.get("error") or f"HTTP {status}")
            raise BackendError(
                code,
                message,
                status=status,
                detail=body.get("detail"),
                retryable=status >= 500
                or status == 429
                or code
                in {
                    "DESK_INVENTORY",
                    "DESK_PAUSED",
                    "QUOTE_EXPIRED",
                    "CHAIN_ERROR",
                    "SIMULATION_FAILED",
                },
            )
        if isinstance(payload, Mapping) and payload.get("ok") is False:
            code = str(payload.get("code") or "ERROR")
            raise BackendError(
                code,
                str(payload.get("message") or code),
                status=status,
                detail=payload.get("detail"),
            )
        return payload

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.request("POST", path, **kwargs)


class ApiBackend(_HttpBase):
    """Store + desk over the HTTP API."""

    # --------------------------------------------------------------- health
    def health(self) -> dict[str, Any]:
        return self.get("/health")

    def config(self) -> dict[str, Any]:
        return self.get("/v1/config")

    def balances(self, wallet: str | None = None) -> dict[str, Any]:
        target = wallet or self.payer
        if not target:
            raise BackendError("VALIDATION", "wallet is required")
        return self.get("/v1/balances", params={"wallet": target}, payer=target)

    # ---------------------------------------------------------------- rules
    def list_rules(self, payer: str) -> list[RuleView]:
        try:
            payload = self.get("/v1/rules", params={"payer": payer}, payer=payer)
        except BackendError as exc:
            if exc.code in {"NOT_FOUND", "HTTP_404"}:
                return []
            raise
        return [RuleView.from_api(raw) for raw in coerce_list(payload, "rules")]

    # -------------------------------------------------------------- payouts
    def list_payouts(
        self,
        payer: str,
        *,
        statuses: Sequence[str] | None = None,
        since: Any = None,
    ) -> list[PayoutView]:
        payload = self.get("/v1/payouts", params={"payer": payer}, payer=payer)
        payouts = [PayoutView.from_api(raw) for raw in coerce_list(payload, "payouts")]
        if statuses:
            wanted = {s.lower() for s in statuses}
            payouts = [p for p in payouts if p.status.lower() in wanted]
        since_dt = parse_dt(since) if since is not None else None
        if since_dt is not None:
            filtered = []
            for payout in payouts:
                created = parse_dt(payout.created_at)
                if created is None or created >= since_dt:
                    filtered.append(payout)
            payouts = filtered
        return payouts

    def create_payout(
        self, quote_id: str, *, auto_submit: bool = False, payer: str | None = None
    ) -> PayoutView:
        payload = self.post(
            "/v1/payouts",
            json_body={"quote_id": quote_id, "auto_submit": bool(auto_submit)},
            payer=payer,
        )
        return PayoutView.from_api(_unwrap(payload, "payout"))

    def get_payout(self, payout_id: str) -> PayoutView:
        payload = self.get(f"/v1/payouts/{payout_id}")
        return PayoutView.from_api(_unwrap(payload, "payout"))

    def get_receipt(self, receipt_id: str) -> dict[str, Any]:
        payload = self.get(f"/v1/receipts/{receipt_id}")
        if isinstance(payload, Mapping) and isinstance(payload.get("receipt"), Mapping):
            return dict(payload["receipt"])
        return dict(payload) if isinstance(payload, Mapping) else {}

    # -------------------------------------------------------------- quotes
    def create_quote(self, *, payee_id: str, amount_in_usdc: int, payer: str) -> QuoteView:
        payload = self.post(
            "/v1/quotes",
            json_body={"payee_id": payee_id, "amount_in_usdc": int(amount_in_usdc)},
            payer=payer,
        )
        return QuoteView.from_api(_unwrap(payload, "quote"))

    def desk_state(self, payer: str | None = None) -> dict[str, Any]:
        payload = self.get("/v1/desk/state", payer=payer)
        if isinstance(payload, Mapping) and isinstance(payload.get("desk"), Mapping):
            return dict(payload["desk"])
        return dict(payload) if isinstance(payload, Mapping) else {}

    # ------------------------------------------------------------- payees
    def create_payee(self, name: str, wallet: str) -> dict[str, Any]:
        payload = self.post("/v1/payees", json_body={"name": name, "wallet": wallet})
        return dict(_unwrap(payload, "payee"))

    def list_payees(self) -> list[dict[str, Any]]:
        payload = self.get("/v1/payees")
        return [dict(raw) for raw in coerce_list(payload, "payees")]


class ChainClient(_HttpBase):
    """Read-only chain adapter client. Never signs."""

    def health(self) -> dict[str, Any]:
        return self.get("/health")

    def verify_receipt(self, *, txid: str, memo_hash: str) -> dict[str, Any]:
        payload = self.post(
            "/verify-receipt", json_body={"txid": txid, "memo_hash": memo_hash}
        )
        return dict(payload) if isinstance(payload, Mapping) else {"ok": False}

    def balances(self, wallet: str) -> dict[str, Any]:
        return self.get("/balances", params={"wallet": wallet})


class Backend:
    """Bundle with the three ports the runner uses."""

    def __init__(self, api: ApiBackend, chain: ChainClient | None = None) -> None:
        self.api = api
        self.chain = chain

    # StorePort + DeskPort delegate to the API
    def list_rules(self, payer: str) -> list[RuleView]:
        return self.api.list_rules(payer)

    def list_payouts(self, payer: str, **kwargs: Any) -> list[PayoutView]:
        return self.api.list_payouts(payer, **kwargs)

    def create_payout(
        self, quote_id: str, *, auto_submit: bool = False, payer: str | None = None
    ) -> PayoutView:
        return self.api.create_payout(quote_id, auto_submit=auto_submit, payer=payer)

    def get_payout(self, payout_id: str) -> PayoutView:
        return self.api.get_payout(payout_id)

    def create_quote(self, *, payee_id: str, amount_in_usdc: int, payer: str) -> QuoteView:
        return self.api.create_quote(
            payee_id=payee_id, amount_in_usdc=amount_in_usdc, payer=payer
        )

    def desk_state(self, payer: str | None = None) -> dict[str, Any]:
        return self.api.desk_state(payer=payer)


def api_url_from_env() -> str:
    explicit = os.environ.get("NR_API_URL")
    if explicit:
        return explicit
    host = os.environ.get("NR_API_HOST", "127.0.0.1")
    port = os.environ.get("NR_API_PORT", "8790")
    return f"http://{host}:{port}"


def chain_url_from_env() -> str:
    explicit = os.environ.get("NR_CHAIN_URL")
    if explicit:
        return explicit
    port = os.environ.get("NR_CHAIN_PORT", "8791")
    return f"http://127.0.0.1:{port}"


def build_backend(
    *,
    api_url: str | None = None,
    chain_url: str | None = None,
    payer: str | None = None,
    dev_mode: bool | None = None,
    timeout: float = 15.0,
) -> Backend:
    """Wire the worker from the environment. Lazy: safe while B1/B2 build."""
    if dev_mode is None:
        dev_mode = _env_bool("NR_DEV_MODE", True)
    api = ApiBackend(
        api_url or api_url_from_env(),
        payer=payer,
        dev_mode=dev_mode,
        timeout=timeout,
    )
    chain = ChainClient(
        chain_url or chain_url_from_env(),
        payer=payer,
        dev_mode=dev_mode,
        timeout=timeout,
    )
    return Backend(api, chain)

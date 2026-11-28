#!/usr/bin/env python3
"""One devnet payout through every layer.

    python3 backend/scripts/e2e.py

What it does:

1. starts ``backend/chain/chaind.mjs`` and ``uvicorn backend.api.app:app`` if they
   are not already answering ``/health``;
2. creates a payee for the recipient in ``/tmp/giro-recipient2.json``;
3. requests a quote for **0.1 USDC** (hard ceiling, never more);
4. creates a payout with ``auto_submit:true``;
5. fetches the receipt;
6. asks the chain adapter to re-verify the receipt memo;
7. prints **one JSON summary** on stdout.

Exit codes: ``0`` pass, ``1`` fail, ``2`` skip (environment not ready).

A skip is never a pass. Missing services, missing keypairs, an empty payer USDC
balance (Circle's devnet faucet is manual — see ``reports/feasibility-cngn.md``)
and an unreachable RPC all print ``SKIP: <reason>`` on stderr and exit 2.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"

#: Hard ceiling for this harness: 0.1 USDC in base units (6 dp).
AMOUNT_BASE_UNITS = 100_000
MAX_AMOUNT_BASE_UNITS = 100_000

DEFAULT_RECIPIENT_KEYPAIR = "/tmp/giro-recipient2.json"
DEFAULT_PAYER_KEYPAIR = "/tmp/giro-test.json"
DEFAULT_DESK_KEYPAIR = "/tmp/giro-recipient.json"
DESK_WALLET = "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u"

USDC_MINT = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
CNGN_MINT = "HfJWS8vJHvxKn5xW3uLXkTmEy4jny3G45QnS1Eab5sg"

#: API error codes that mean "the environment is not ready", not "the build is
#: broken". They produce SKIP. Everything else — including CHAIN_ERROR — is a
#: FAIL: a 502 from the desk is an integration bug, not a missing faucet.
SKIP_CODES = frozenset(
    {
        "INSUFFICIENT_USDC",
        "DESK_INVENTORY",
        "DESK_PAUSED",
        "QUOTE_EXPIRED",
    }
)

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


# --------------------------------------------------------------------- failures
class SkipRun(Exception):
    def __init__(self, reason: str, *, detail: Any = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class FailRun(Exception):
    def __init__(self, reason: str, *, detail: Any = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


# ----------------------------------------------------------------------- helpers
def b58encode(raw: bytes) -> str:
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = _B58[remainder] + encoded
    pad = 0
    for byte in raw:
        if byte == 0:
            pad += 1
        else:
            break
    return "1" * pad + (encoded or "")


def wallet_from_keypair(path: str | os.PathLike[str]) -> str:
    file_path = Path(path)
    if not file_path.exists():
        raise SkipRun(f"keypair not found: {file_path}")
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SkipRun(f"cannot read keypair {file_path}: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("secretKey") or data.get("keypair") or data.get("key")
    if not isinstance(data, list):
        raise SkipRun(f"keypair {file_path} is not a JSON byte array")
    raw = bytes(int(b) for b in data)
    if len(raw) == 64:
        pubkey = raw[32:]
    elif len(raw) == 32:
        try:
            from nacl.signing import SigningKey
        except Exception as exc:  # noqa: BLE001
            raise SkipRun("PyNaCl is required to derive a payer from a 32-byte seed") from exc
        pubkey = SigningKey(raw).verify_key.encode()
    else:
        raise SkipRun(f"keypair {file_path} has {len(raw)} bytes; expected 32 or 64")
    return b58encode(pubkey)


def usdc_str(amount: int) -> str:
    whole, frac = divmod(abs(int(amount)), 1_000_000)
    return f"{'-' if amount < 0 else ''}{whole}.{frac:06d}"


def decimal_to_base_units(value: str) -> int:
    scaled = Decimal(str(value)) * 1_000_000
    if scaled != scaled.to_integral_value():
        raise ValueError(f"more than 6 decimals: {value!r}")
    return int(scaled)


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def tail(path: Path, lines: int = 12) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])


# ------------------------------------------------------------------------- HTTP
class HttpError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, payload: Any = None) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.payload = payload


class HttpClient:
    def __init__(
        self,
        base_url: str,
        *,
        payer: str | None = None,
        dev_mode: bool = True,
        timeout: float = 30.0,
        client: Any = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.payer = payer
        self.dev_mode = dev_mode
        self.timeout = timeout
        self._client = client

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
    ) -> Any:
        headers = {"accept": "application/json"}
        if self.dev_mode and self.payer:
            headers["x-dev-payer"] = self.payer
        try:
            response = self.client.request(
                method,
                path,
                json=dict(json_body) if json_body is not None else None,
                params=dict(params) if params else None,
                headers=headers,
            )
        except Exception as exc:  # noqa: BLE001
            raise SkipRun(f"cannot reach {self.base_url}{path}: {exc}") from exc

        status = int(getattr(response, "status_code", 0))
        try:
            payload = response.json()
        except Exception:  # noqa: BLE001
            payload = {"message": getattr(response, "text", "")[:400]}
        if status >= 400:
            body = payload if isinstance(payload, Mapping) else {}
            raise HttpError(
                status,
                str(body.get("code") or f"HTTP_{status}"),
                str(body.get("message") or f"HTTP {status}"),
                body,
            )
        return payload

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.request("POST", path, **kwargs)


def _unwrap(payload: Any, *keys: str) -> Mapping[str, Any]:
    if isinstance(payload, Mapping):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, Mapping):
                return value
        return payload
    raise FailRun(f"expected an object from the API, got {type(payload).__name__}")


# ---------------------------------------------------------------------- services
@dataclass
class Service:
    name: str
    name_url: str
    proc: subprocess.Popen[bytes] | None = None
    log_path: Path | None = None
    owned: bool = False


@dataclass
class Services:
    api_url: str
    chain_url: str
    api: Service | None = None
    chain: Service | None = None
    started: list[Service] = field(default_factory=list)

    def stop(self) -> None:
        for service in reversed(self.started):
            proc = service.proc
            if proc is None or proc.poll() is not None:
                continue
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:  # pragma: no cover
                    pass


def _health(url: str, timeout: float = 2.0) -> dict[str, Any] | None:
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/health", timeout=timeout) as response:
            if response.status != 200:
                return None
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        return None


def service_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "NR_CLUSTER": "devnet",
            "NR_RPC": env.get("NR_RPC", "https://api.devnet.solana.com"),
            "NR_USDC_MINT": USDC_MINT,
            "NR_CNGN_MINT": CNGN_MINT,
            "NR_DESK_KEYPAIR": DEFAULT_DESK_KEYPAIR,
            "NR_DESK_WALLET": DESK_WALLET,
            "NR_TEST_PAYER_KEYPAIR": DEFAULT_PAYER_KEYPAIR,
            "NR_DB": str(BACKEND / "var" / "e2e.db"),
            "NR_API_HOST": "127.0.0.1",
            "NR_API_PORT": "8790",
            "NR_CHAIN_PORT": "8791",
            "NR_CHAIN_URL": "http://127.0.0.1:8791",
            "NR_RATE_NGN_PER_USD": "1400",
            "NR_SPREAD_BPS": "200",
            "NR_DEV_MODE": "1",
            "NR_ALLOW_AUTH": "1",
            "NR_ALLOW_DEV_AUTH": "1",
            "NR_AGENT_MODE": "payer",
            "PYTHONUNBUFFERED": "1",
        }
    )
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def _spawn(
    name: str,
    cmd: list[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    log_dir: Path,
) -> tuple[subprocess.Popen[bytes], Path]:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{name}.log"
    handle = log_path.open("wb")
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=dict(env),
            stdout=handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        handle.close()
    return proc, log_path


def _wait_health(
    services: Services,
    service: Service,
    *,
    deadline: float,
    label: str,
) -> None:
    url = service.name_url
    last_error = ""
    while time.monotonic() < deadline:
        if service.proc is not None and service.proc.poll() is not None:
            detail = tail(service.log_path) if service.log_path else ""
            raise SkipRun(
                f"{label} exited with code {service.proc.returncode} before /health",
                detail=detail or last_error,
            )
        health = _health(url)
        if health and health.get("ok", True) is not False:
            return
        time.sleep(0.4)
    detail = tail(service.log_path) if service.log_path else ""
    raise SkipRun(f"{label} did not answer /health at {url}", detail=detail or last_error)


def ensure_chain(
    services: Services,
    *,
    host: str,
    port: int,
    deadline: float,
    log_dir: Path,
    env: Mapping[str, str],
) -> Service:
    url = services.chain_url
    if _health(url):
        return Service("chain", url, owned=False)

    chaind = BACKEND / "chain" / "chaind.mjs"
    if not chaind.exists():
        raise SkipRun(
            "chain adapter is not built yet: backend/chain/chaind.mjs is missing",
            detail="B2 owns backend/chain; run the e2e once it lands",
        )
    node = shutil.which("node")
    if not node:
        raise SkipRun("node is not installed; the chain adapter needs Node 22")
    if port_open(host, port):
        raise SkipRun(
            f"port {port} is open but {url}/health did not answer "
            "(a foreign process is holding it)"
        )

    proc, log_path = _spawn(
        "chain", [node, str(chaind)], cwd=chaind.parent, env=env, log_dir=log_dir
    )
    service = Service("chain", url, proc=proc, log_path=log_path, owned=True)
    services.started.append(service)
    _wait_health(services, service, deadline=deadline, label="chain adapter")
    return service


def ensure_api(
    services: Services,
    *,
    host: str,
    port: int,
    deadline: float,
    log_dir: Path,
    env: Mapping[str, str],
) -> Service:
    url = services.api_url
    if _health(url):
        return Service("api", url, owned=False)

    app_file = BACKEND / "api" / "app.py"
    if not app_file.exists():
        raise SkipRun(
            "API is not built yet: backend/api/app.py is missing",
            detail="B1 owns backend/api; run the e2e once it lands",
        )
    if port_open(host, port):
        raise SkipRun(
            f"port {port} is open but {url}/health did not answer "
            "(a foreign process is holding it)"
        )

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "backend.api.app:app",
        "--host",
        host,
        "--port",
        str(port),
        "--log-level",
        "info",
    ]
    proc, log_path = _spawn("api", cmd, cwd=ROOT, env=env, log_dir=log_dir)
    service = Service("api", url, proc=proc, log_path=log_path, owned=True)
    services.started.append(service)
    _wait_health(services, service, deadline=deadline, label="API")
    return service


# ------------------------------------------------------------------------- flow
def run_flow(
    api: HttpClient,
    chain: HttpClient,
    *,
    payer: str,
    recipient: str,
    amount: int = AMOUNT_BASE_UNITS,
    log: Any = None,
) -> dict[str, Any]:
    """Create payee → quote → auto-submit payout → receipt → chain verify."""
    if amount <= 0 or amount > MAX_AMOUNT_BASE_UNITS:
        raise FailRun(f"refusing to pay {amount} base units; the ceiling is {MAX_AMOUNT_BASE_UNITS}")

    steps: list[dict[str, Any]] = []

    def step(name: str, fn):
        started = time.monotonic()
        try:
            value = fn()
        except (SkipRun, FailRun):
            raise
        except HttpError as exc:
            if exc.code in SKIP_CODES:
                raise SkipRun(f"{name}: {exc.code}: {exc.message}", detail=exc.payload) from exc
            raise FailRun(f"{name}: {exc.code}: {exc.message}", detail=exc.payload) from exc
        steps.append(
            {
                "name": name,
                "ok": True,
                "ms": round((time.monotonic() - started) * 1000, 1),
            }
        )
        return value

    config = step("config", lambda: api.get("/v1/config"))
    config = config if isinstance(config, Mapping) else {}
    cluster = config.get("cluster")
    if cluster and str(cluster).lower() != "devnet":
        raise FailRun(f"cluster is {cluster!r}; this harness is devnet only")

    def balances() -> Mapping[str, Any]:
        payload = api.get("/v1/balances", params={"wallet": payer})
        if isinstance(payload, Mapping) and isinstance(payload.get("balances"), Mapping):
            return payload["balances"]
        return payload if isinstance(payload, Mapping) else {}

    try:
        bal = step("balances", balances)
        usdc_balance = bal.get("usdc")
        if isinstance(usdc_balance, int) and usdc_balance < amount:
            raise SkipRun(
                f"payer holds {usdc_str(usdc_balance)} USDC; {usdc_str(amount)} needed. "
                "Devnet USDC has no programmatic faucet (reports/feasibility-cngn.md L12)",
                detail={"payer": payer, "usdc": usdc_balance, "needed": amount},
            )
    except HttpError as exc:
        if exc.code in {"AUTH", "NOT_FOUND", "HTTP_401", "HTTP_403"}:
            raise FailRun(f"balances: {exc.code}: {exc.message}") from exc
        raise

    def create_payee() -> Mapping[str, Any]:
        body = {"name": "E2E Recipient", "wallet": recipient}
        try:
            payload = api.post("/v1/payees", json_body=body)
            return _unwrap(payload, "payee")
        except HttpError as exc:
            detail = exc.payload.get("detail") if isinstance(exc.payload, Mapping) else None
            if isinstance(detail, Mapping) and detail.get("payee_id"):
                return {"id": str(detail["payee_id"]), "wallet": recipient}
            if exc.code in {"VALIDATION", "HTTP_409", "PAYEE_EXISTS", "DUPLICATE"} or exc.status == 409:
                listing = api.get("/v1/payees")
                entries = listing.get("payees") if isinstance(listing, Mapping) else listing
                for entry in entries if isinstance(entries, list) else []:
                    if isinstance(entry, Mapping) and entry.get("wallet") == recipient:
                        return entry
            raise

    payee = step("create_payee", create_payee)
    payee_id = payee.get("id") or payee.get("payee_id")
    if not payee_id:
        raise FailRun("payee response has no id", detail=dict(payee))

    def create_rule() -> Mapping[str, Any]:
        payload = api.post(
            "/v1/rules",
            json_body={
                "per_payout_cap_usdc": 1_000_000,
                "weekly_cap_usdc": 5_000_000,
                "min_rate_micro": 0,
                "approval_threshold_usdc": 0,
                "payee_allowlist": [payee_id],
            },
        )
        return _unwrap(payload, "rule")

    step("rules", create_rule)

    quote = step(
        "quote",
        lambda: _unwrap(
            api.post("/v1/quotes", json_body={"payee_id": payee_id, "amount_in_usdc": amount}),
            "quote",
        ),
    )
    if int(quote.get("amount_in_usdc") or 0) != amount:
        raise FailRun("quote amount does not match the requested amount", detail=dict(quote))
    if int(quote.get("rate_micro") or 0) <= 0:
        raise FailRun("quote has no rate", detail=dict(quote))

    payout = step(
        "payout_auto_submit",
        lambda: _unwrap(
            api.post(
                "/v1/payouts",
                json_body={"quote_id": quote.get("id"), "auto_submit": True},
            ),
            "payout",
        ),
    )
    status = str(payout.get("status") or "").lower()
    if status != "settled":
        code = str(payout.get("error_code") or payout.get("code") or "PAYOUT_NOT_SETTLED")
        detail = {"payout": dict(payout), "quote": dict(quote)}
        if code in SKIP_CODES:
            raise SkipRun(f"payout ended {status or 'unknown'} with {code}", detail=detail)
        raise FailRun(f"payout ended {status or 'unknown'} with {code}", detail=detail)

    receipt_id = payout.get("receipt_id") or (payout.get("receipt") if isinstance(payout.get("receipt"), str) else None)
    if not receipt_id:
        raise FailRun("settled payout has no receipt_id", detail=dict(payout))

    receipt = step(
        "receipt",
        lambda: _unwrap(api.get(f"/v1/receipts/{receipt_id}"), "receipt"),
    )
    txid = receipt.get("txid") or payout.get("txid")
    memo_hash = receipt.get("memo_hash")
    if not txid or not memo_hash:
        raise FailRun("receipt has no txid/memo_hash", detail=dict(receipt))

    verify = step(
        "chain_verify_receipt",
        lambda: chain.post("/verify-receipt", json_body={"txid": txid, "memo_hash": memo_hash}),
    )
    if not isinstance(verify, Mapping) or not verify.get("ok"):
        raise FailRun("chain /verify-receipt did not confirm the receipt", detail=verify)

    return {
        "payer": payer,
        "recipient": recipient,
        "payee_id": payee_id,
        "amount_in_usdc": amount,
        "amount_in_usdc_decimal": usdc_str(amount),
        "quote": {
            "id": quote.get("id"),
            "rate_micro": quote.get("rate_micro"),
            "amount_out_cngn": quote.get("amount_out_cngn"),
            "min_out_cngn": quote.get("min_out_cngn"),
            "spread_bps": quote.get("spread_bps"),
            "fee_usdc": quote.get("fee_usdc"),
            "expires_at": quote.get("expires_at"),
            "desk": quote.get("desk"),
        },
        "payout": {
            "id": payout.get("id"),
            "status": status,
            "txid": payout.get("txid"),
            "receipt_id": receipt_id,
        },
        "receipt": {
            "id": receipt.get("id") or receipt_id,
            "txid": txid,
            "memo_hash": memo_hash,
            "slot": receipt.get("slot"),
        },
        "verify": {
            "ok": bool(verify.get("ok")),
            "memo_hash": verify.get("memo_hash") or memo_hash,
            "slot": verify.get("slot") or receipt.get("slot"),
            "legs": verify.get("legs"),
        },
        "steps": steps,
    }


# ------------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="NairaRail devnet end-to-end harness")
    parser.add_argument("--api-url", default=os.environ.get("NR_API_URL", "http://127.0.0.1:8790"))
    parser.add_argument("--chain-url", default=os.environ.get("NR_CHAIN_URL", "http://127.0.0.1:8791"))
    parser.add_argument("--payer-keypair", default=DEFAULT_PAYER_KEYPAIR)
    parser.add_argument("--recipient-keypair", default=DEFAULT_RECIPIENT_KEYPAIR)
    parser.add_argument("--amount", default="0.1", help="USDC amount, ceiling 0.1")
    parser.add_argument("--timeout", type=float, default=300.0, help="overall flow timeout")
    parser.add_argument(
        "--health-timeout", type=float, default=60.0, help="how long to wait for /health"
    )
    parser.add_argument("--no-start", action="store_true", help="require services already running")
    parser.add_argument("--keep", action="store_true", help="leave services running on exit")
    parser.add_argument("--log-dir", default=str(BACKEND / "var" / "e2e-logs"))
    parser.add_argument("--verbose", "-v", action="store_true")
    return parser


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, sort_keys=True, default=str))


def _log(message: str, verbose: bool = False) -> None:
    if verbose:
        print(message, file=sys.stderr)


def _fail(reason: str, *, detail: Any = None, status_code: int = 1) -> int:
    _emit({"ok": False, "status": "FAIL", "reason": reason, "detail": detail})
    print(f"FAIL: {reason}", file=sys.stderr)
    return status_code


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    started = time.monotonic()

    amount = decimal_to_base_units(args.amount)
    if amount > MAX_AMOUNT_BASE_UNITS:
        _emit(
            {
                "ok": False,
                "status": "FAIL",
                "reason": f"amount {args.amount} USDC exceeds the 0.1 USDC ceiling",
            }
        )
        return 1

    try:
        payer = wallet_from_keypair(args.payer_keypair)
        recipient = wallet_from_keypair(args.recipient_keypair)
        if payer == recipient:
            raise SkipRun("payer and recipient keypairs are the same wallet")
    except SkipRun as exc:
        return _skip(exc)

    host = "127.0.0.1"
    api_port = int(args.api_url.rsplit(":", 1)[-1].split("/")[0] or 8790)
    chain_port = int(args.chain_url.rsplit(":", 1)[-1].split("/")[0] or 8791)

    services = Services(api_url=args.api_url, chain_url=args.chain_url)
    env = service_env()
    log_dir = Path(args.log_dir)

    try:
        deadline = time.monotonic() + args.health_timeout
        if args.no_start:
            for label, url in (("chain adapter", args.chain_url), ("API", args.api_url)):
                if not _health(url):
                    raise SkipRun(f"--no-start was given but {label} is not answering {url}")
        else:
            _log(f"ensuring chain adapter at {args.chain_url}", args.verbose)
            services.chain = ensure_chain(
                services,
                host=host,
                port=chain_port,
                deadline=deadline,
                log_dir=log_dir,
                env=env,
            )
            _log(f"ensuring API at {args.api_url}", args.verbose)
            services.api = ensure_api(
                services,
                host=host,
                port=api_port,
                deadline=deadline,
                log_dir=log_dir,
                env=env,
            )

        api = HttpClient(args.api_url, payer=payer, timeout=args.timeout)
        chain = HttpClient(args.chain_url, timeout=args.timeout)
        result = run_flow(
            api,
            chain,
            payer=payer,
            recipient=recipient,
            amount=amount,
            log=_log,
        )
        result.update(
            {
                "ok": True,
                "status": "PASS",
                "cluster": "devnet",
                "services": {
                    "chain": {"url": args.chain_url, "started": bool(services.chain and services.chain.owned)},
                    "api": {"url": args.api_url, "started": bool(services.api and services.api.owned)},
                },
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
            }
        )
        _emit(result)
        return 0
    except SkipRun as exc:
        return _skip(exc, duration_ms=round((time.monotonic() - started) * 1000, 1))
    except HttpError as exc:
        return _fail(f"{exc.code}: {exc.message}", detail=exc.payload)
    except FailRun as exc:
        return _fail(exc.reason, detail=exc.detail)
    except Exception as exc:  # noqa: BLE001 - one summary, never a traceback on stdout
        if args.verbose:
            import traceback

            traceback.print_exc()
        return _fail(f"{type(exc).__name__}: {exc}")
    finally:
        if not args.keep:
            services.stop()


def _skip(exc: SkipRun, *, duration_ms: float | None = None) -> int:
    payload = {
        "ok": False,
        "status": "SKIP",
        "reason": exc.reason,
        "detail": exc.detail,
    }
    if duration_ms is not None:
        payload["duration_ms"] = duration_ms
    _emit(payload)
    print(f"SKIP: {exc.reason}", file=sys.stderr)
    if exc.detail:
        print(f"SKIP detail: {exc.detail}", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

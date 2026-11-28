"""Operations admin API.

Mounted by :mod:`backend.server` at ``/v1/admin``. Every endpoint requires the
``X-Admin-Token`` header to equal ``NR_ADMIN_TOKEN``. When the env var is not
set, the API answers a typed ``503`` instead of silently allowing access.

The desk and the ops store are resolved lazily. B2's desk may not exist yet, in
which case read endpoints fall back to the chain adapter's balances and
mutating endpoints return a typed ``503`` — never a traceback.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hmac
import importlib
import inspect
import os
import threading
import time
from typing import Any, Mapping

import httpx
from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse

from .. import __version__
from ..config import Config, load_config
from ..core.errors import AUTH, CHAIN_ERROR, CHAIN_UNAVAILABLE
from ..core.timeutil import utcnow_iso

router = APIRouter(prefix="/v1/admin", tags=["admin"], include_in_schema=False)

STARTED_AT = time.time()
_TOKEN_ENV = "NR_ADMIN_TOKEN"


# --------------------------------------------------------------------- helpers
class _AdminProblem(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = dict(detail) if detail else None


def _error(
    status: int,
    code: str,
    message: str,
    detail: Mapping[str, Any] | None = None,
) -> JSONResponse:
    payload: dict[str, Any] = {"ok": False, "code": code, "message": message}
    if detail is not None:
        payload["detail"] = dict(detail)
    return JSONResponse(status_code=status, content=payload)


def _guard(supplied: str | None) -> JSONResponse | None:
    expected = (os.environ.get(_TOKEN_ENV) or "").strip()
    if not expected:
        return _error(503, AUTH, "admin API is not configured (NR_ADMIN_TOKEN is unset)")
    if not supplied:
        return _error(401, AUTH, "admin token is required")
    if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        return _error(401, AUTH, "invalid admin token")
    return None


def _request_id(request: Request) -> str | None:
    try:
        return getattr(request.state, "request_id", None)
    except Exception:  # pragma: no cover - bare app without middleware
        return None


def _config(request: Request) -> Config:
    candidate = getattr(request.app.state, "config", None)
    if candidate is not None and hasattr(candidate, "cluster"):
        return candidate
    try:
        return load_config()
    except Exception:  # pragma: no cover - invalid env must not break admin
        return Config()


def _resolve(value: Any) -> Any:
    """Resolve a sync or async desk call from a sync route handler."""

    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)

    # A running loop in this thread: run the coroutine on a short-lived thread.
    box: dict[str, Any] = {}

    def runner() -> None:
        try:
            box["value"] = asyncio.run(value)
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            box["error"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join(10)
    if "error" in box:
        raise box["error"]
    if "value" not in box:
        raise TimeoutError("async desk call timed out")
    return box["value"]


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    for attr in ("to_dict", "as_dict", "_asdict"):
        method = getattr(value, attr, None)
        if callable(method):
            result = method()
            if isinstance(result, Mapping):
                return dict(result)
    if hasattr(value, "__dict__"):
        return {
            key: item for key, item in vars(value).items() if not key.startswith("_")
        }
    raise TypeError(f"unsupported desk value: {type(value).__name__}")


def _desk_object(app: Any, config: Config) -> Any | None:
    """Find B2's desk.

    The composed server always injects the same object the API uses
    (``app.state.desk``, a ``LazyDeskPort``). A module-level singleton is
    accepted too. Classes are deliberately **not** instantiated here: a second
    ``DeskService`` would own a different inventory and pausing it would not
    pause the API.
    """

    injected = getattr(app.state, "desk", None)
    if injected is not None:
        return injected

    for module_name in ("backend.desk.service", "backend.desk"):
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue

        for attr in ("desk", "service", "DESK", "desk_service"):
            candidate = getattr(module, attr, None)
            if candidate is None or inspect.ismodule(candidate):
                continue
            if _has_desk_surface(candidate):
                return candidate

        if _has_desk_surface(module):
            return module

    return None


def _has_desk_surface(candidate: Any) -> bool:
    return any(
        callable(getattr(candidate, name, None))
        for name in (
            "state",
            "desk_state",
            "get_state",
            "pause",
            "resume",
            "set_paused",
        )
    )


def _has_control_surface(candidate: Any) -> bool:
    return any(
        callable(getattr(candidate, name, None))
        for name in ("pause", "resume", "set_paused")
    )


def _control_target(desk: Any) -> Any | None:
    """Resolve the object that can pause/resume.

    B1's ``LazyDeskPort`` exposes ``state`` but not ``pause``; the real
    ``DeskService`` lives on the port's ``_object``. Reuse that instance rather
    than constructing a second desk.
    """

    if _has_control_surface(desk):
        return desk

    inner = getattr(desk, "_object", None)
    if inner is not None and _has_control_surface(inner):
        return inner

    loader = getattr(desk, "_load", None)
    if callable(loader):
        try:
            loader()
        except Exception:
            pass
        inner = getattr(desk, "_object", None)
        if inner is not None and _has_control_surface(inner):
            return inner

    # A lazy port instantiates its object on first use; a state read is the
    # documented call and makes the same instance available for control.
    state_reader = getattr(desk, "state", None)
    if callable(state_reader):
        try:
            state_reader()
        except Exception:
            pass
        inner = getattr(desk, "_object", None)
        if inner is not None and _has_control_surface(inner):
            return inner

    return None


def _desk_state(desk: Any) -> dict[str, Any]:
    for name in ("state", "desk_state", "get_state"):
        method = getattr(desk, name, None)
        if callable(method):
            return _mapping(_resolve(method()))
    raise RuntimeError("desk exposes no state() callable")


def _desk_or_problem(app: Any, config: Config) -> Any:
    desk = _desk_object(app, config)
    if desk is None:
        raise _AdminProblem(
            503,
            CHAIN_UNAVAILABLE,
            "desk is unavailable",
            {"component": "desk", "reason": "backend.desk is not importable"},
        )
    return desk


def _toggle_desk(app: Any, config: Config, paused: bool) -> dict[str, Any]:
    desk = _desk_or_problem(app, config)
    target = _control_target(desk)
    if target is None:
        raise _AdminProblem(
            503,
            CHAIN_UNAVAILABLE,
            "desk does not expose pause/resume on the shared instance",
            {"component": "desk"},
        )

    primary, fallback = ("pause", "set_paused") if paused else ("resume", "set_paused")

    method = getattr(target, primary, None)
    used = primary if callable(method) else None
    if used is None:
        method = getattr(target, fallback, None)
        used = fallback if callable(method) else None
    if used is None or method is None:  # pragma: no cover - _control_target checked
        raise _AdminProblem(
            503,
            CHAIN_UNAVAILABLE,
            "desk does not expose pause/resume",
            {"component": "desk", "tried": [primary, fallback]},
        )

    try:
        if used == "set_paused":
            _resolve(method(paused))
        else:
            try:
                _resolve(method())
            except TypeError:
                _resolve(method(paused))
    except _AdminProblem:
        raise
    except Exception as exc:
        raise _AdminProblem(
            502,
            CHAIN_ERROR,
            "desk refused the state change",
            {"component": "desk", "reason": type(exc).__name__},
        ) from None

    try:
        return _desk_state(desk)
    except Exception:
        return {"paused": paused, "updated_at": utcnow_iso()}


def _chain_health(config: Config) -> dict[str, Any]:
    url = f"{config.chain_url.rstrip('/')}/health"
    try:
        response = httpx.get(url, timeout=1.5)
    except Exception as exc:
        return {
            "ok": False,
            "url": config.chain_url,
            "error": type(exc).__name__,
        }
    payload: dict[str, Any] = {}
    try:
        decoded = response.json()
        if isinstance(decoded, Mapping):
            payload = dict(decoded)
    except ValueError:
        payload = {}
    return {
        "ok": response.status_code == 200 and bool(payload.get("ok", True)),
        "url": config.chain_url,
        "status": response.status_code,
        "cluster": payload.get("cluster"),
    }


def _chain_balances(config: Config) -> dict[str, Any] | None:
    url = f"{config.chain_url.rstrip('/')}/balances"
    try:
        response = httpx.get(
            url, params={"wallet": config.desk_wallet}, timeout=3.0
        )
        if response.status_code >= 400:
            return None
        payload = response.json()
    except Exception:
        return None
    if not isinstance(payload, Mapping):
        return None
    return dict(payload)


def _desk_health(app: Any, config: Config) -> dict[str, Any]:
    desk = _desk_object(app, config)
    if desk is None:
        return {
            "ok": False,
            "source": "unavailable",
            "state": None,
            "reason": "backend.desk is not importable",
        }
    try:
        state = _desk_state(desk)
    except Exception as exc:
        return {
            "ok": False,
            "source": "desk",
            "state": None,
            "reason": type(exc).__name__,
        }
    return {"ok": True, "source": "desk", "state": state}


# -------------------------------------------------------------------- endpoints
@router.get("/health")
def admin_health(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> Any:
    denied = _guard(x_admin_token)
    if denied is not None:
        return denied
    config = _config(request)
    chain = _chain_health(config)
    desk = _desk_health(request.app, config)
    return {
        "ok": bool(chain.get("ok")) and bool(desk.get("ok")),
        "service": {
            "ok": True,
            "version": __version__,
            "cluster": config.cluster,
            "dev_mode": config.dev_mode,
            "uptime_seconds": int(max(0.0, time.time() - STARTED_AT)),
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(STARTED_AT)),
        },
        "chain": chain,
        "desk": desk,
        "time": utcnow_iso(),
        "request_id": _request_id(request),
    }


@router.get("/desk")
def admin_desk(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> Any:
    denied = _guard(x_admin_token)
    if denied is not None:
        return denied
    config = _config(request)
    desk = _desk_object(request.app, config)

    if desk is not None:
        try:
            state = _desk_state(desk)
            return {
                "ok": True,
                "source": "desk",
                "desk": state,
                "paused": bool(state.get("paused", False)),
                "time": utcnow_iso(),
            }
        except Exception as exc:
            reason = type(exc).__name__
    else:
        reason = "backend.desk is not importable"

    balances = _chain_balances(config)
    if balances is not None:
        return {
            "ok": True,
            "source": "chain",
            "desk": {
                "usdc": balances.get("usdc", 0),
                "cngn": balances.get("cngn", 0),
                "sol": balances.get("sol"),
                "rate_micro": config.rate_micro,
                "spread_bps": config.spread_bps,
                "max_usdc": config.max_payout_usdc,
                "paused": None,
                "updated_at": utcnow_iso(),
            },
            "paused": None,
            "warning": "desk state unavailable; showing chain balances only",
            "time": utcnow_iso(),
        }

    return _error(
        503,
        CHAIN_UNAVAILABLE,
        "desk is unavailable",
        {"component": "desk", "reason": reason},
    )


@router.post("/desk/pause")
def admin_pause_desk(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> Any:
    denied = _guard(x_admin_token)
    if denied is not None:
        return denied
    config = _config(request)
    try:
        state = _toggle_desk(request.app, config, True)
    except _AdminProblem as problem:
        return _error(problem.status, problem.code, problem.message, problem.detail)
    return {
        "ok": True,
        "paused": True,
        "source": "desk",
        "desk": state,
        "time": utcnow_iso(),
        "request_id": _request_id(request),
    }


@router.post("/desk/resume")
def admin_resume_desk(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> Any:
    denied = _guard(x_admin_token)
    if denied is not None:
        return denied
    config = _config(request)
    try:
        state = _toggle_desk(request.app, config, False)
    except _AdminProblem as problem:
        return _error(problem.status, problem.code, problem.message, problem.detail)
    return {
        "ok": True,
        "paused": False,
        "source": "desk",
        "desk": state,
        "time": utcnow_iso(),
        "request_id": _request_id(request),
    }


@router.get("/audit")
def admin_audit(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    action: str | None = Query(default=None, max_length=120),
    request_id: str | None = Query(default=None, max_length=128),
    since: float | None = Query(default=None, ge=0),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> Any:
    denied = _guard(x_admin_token)
    if denied is not None:
        return denied
    store = getattr(request.app.state, "ops_store", None)
    if store is None:
        return _error(
            503,
            CHAIN_UNAVAILABLE,
            "audit store is not attached",
            {"component": "ops_store"},
        )
    try:
        events = store.list_audit(
            limit=limit, action=action, request_id=request_id, since=since
        )
    except Exception as exc:
        return _error(
            503,
            CHAIN_UNAVAILABLE,
            "audit store is unavailable",
            {"component": "ops_store", "reason": type(exc).__name__},
        )
    return {
        "ok": True,
        "count": len(events),
        "events": events,
        "time": utcnow_iso(),
    }


__all__ = ["STARTED_AT", "router"]

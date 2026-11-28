"""HTTP operations middleware: request ids, rate limits, idempotency, audit.

One pure-ASGI middleware (no ``BaseHTTPMiddleware``) so request and response
bodies can be observed without breaking streaming or Starlette's exception
handling. It is installed once by :mod:`backend.server`.

Ordering inside a request:

1. assign ``X-Request-Id`` (echo a client id when it is safe, generate otherwise);
2. rate limit by bearer token, wallet or client IP (token bucket);
3. for ``POST /v1/payouts`` with ``Idempotency-Key``: reserve the key, replay a
   stored response, or refuse when the previous attempt is unresolved;
4. pass the request through, add rate-limit and request-id headers;
5. write one JSON access-log line and, for admin/money paths, one audit row.

Idempotency lives in SQLite (``NR_DB``) in ``ops_idempotency``. Audit lives in
``audit_events`` in the same database. Both tables are additive: this module
never migrates or edits the core schema.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Mapping,
    MutableMapping,
    Sequence,
)

from starlette.datastructures import Headers, MutableHeaders

from .logging import get_logger, log_event

ASGIApp = Callable[[MutableMapping[str, Any], Callable[[], Awaitable[Any]], Callable[[Any], Awaitable[None]]], Awaitable[None]]

DEFAULT_DB = "backend/var/nairarail.db"

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_IDEMPOTENCY_KEY_RE = re.compile(r"^[\x20-\x7E]{1,255}$")

#: Response headers preserved for an idempotent replay. ``content-length`` is
#: recomputed from the stored body; hop-by-hop headers are never stored.
_STORED_HEADERS = (
    "content-type",
    "content-encoding",
    "cache-control",
    "etag",
    "location",
)

_IDEMPOTENT_PATHS = frozenset({"/v1/payouts"})
_RATE_EXEMPT_PREFIXES = ("/r/", "/console", "/docs", "/redoc", "/openapi.json")
_RATE_EXEMPT_PATHS = frozenset({"/health", "/v1/admin/health"})


# --------------------------------------------------------------------- settings
@dataclass(frozen=True, slots=True)
class OpsSettings:
    """Knobs read from ``NR_*`` environment variables."""

    db_path: str = DEFAULT_DB
    rate_limit_rpm: int = 60
    idempotency_ttl_hours: int = 24
    idempotency_timeout_seconds: int = 120
    audit_max_rows: int = 20_000
    max_body_bytes: int = 1_048_576
    max_response_bytes: int = 1_048_576
    trust_proxy: bool = False
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "OpsSettings":
        env = os.environ if environ is None else environ

        def text(name: str, default: str) -> str:
            value = env.get(name)
            return default if value is None or not value.strip() else value.strip()

        def integer(name: str, default: int, minimum: int | None = None) -> int:
            raw = env.get(name)
            if raw is None or not str(raw).strip():
                return default
            try:
                value = int(str(raw).strip())
            except (TypeError, ValueError):
                return default
            if minimum is not None and value < minimum:
                return default
            return value

        return cls(
            db_path=text("NR_DB", DEFAULT_DB),
            rate_limit_rpm=integer("NR_RATE_LIMIT_RPM", 60, minimum=0),
            idempotency_ttl_hours=integer("NR_IDEMPOTENCY_TTL_HOURS", 24, minimum=1),
            idempotency_timeout_seconds=integer(
                "NR_IDEMPOTENCY_TIMEOUT_SECONDS", 120, minimum=5
            ),
            audit_max_rows=integer("NR_AUDIT_MAX_ROWS", 20_000, minimum=100),
            max_body_bytes=integer("NR_MAX_BODY_BYTES", 1_048_576, minimum=1024),
            max_response_bytes=integer(
                "NR_MAX_RESPONSE_BYTES", 1_048_576, minimum=1024
            ),
            trust_proxy=text("NR_TRUST_PROXY", "0").lower() in {"1", "true", "yes", "on"},
            log_level=text("NR_LOG_LEVEL", "INFO"),
        )


# ------------------------------------------------------------------------ store
_SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_idempotency (
    scope           TEXT NOT NULL,
    key             TEXT NOT NULL,
    method          TEXT NOT NULL,
    path            TEXT NOT NULL,
    fingerprint     TEXT NOT NULL,
    state           TEXT NOT NULL,          -- in_progress | completed | failed
    status_code     INTEGER,
    content_type    TEXT,
    response_headers TEXT NOT NULL DEFAULT '[]',
    response_body   BLOB,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    PRIMARY KEY (scope, key, method, path)
);
CREATE INDEX IF NOT EXISTS idx_ops_idem_updated ON ops_idempotency(updated_at);

CREATE TABLE IF NOT EXISTS audit_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    epoch       REAL NOT NULL,
    request_id  TEXT,
    actor       TEXT,
    actor_type  TEXT,
    action      TEXT NOT NULL,
    method      TEXT NOT NULL,
    path        TEXT NOT NULL,
    status      INTEGER,
    outcome     TEXT,
    ip          TEXT,
    user_agent  TEXT,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_epoch ON audit_events(epoch DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_events(action, epoch DESC);
CREATE INDEX IF NOT EXISTS idx_audit_request ON audit_events(request_id);
"""


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class OpsStore:
    """SQLite store for idempotency reservations and the audit trail."""

    def __init__(self, path: str | Path = DEFAULT_DB) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(
                parents=True, exist_ok=True
            )
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.path,
            check_same_thread=False,
            timeout=15.0,
        )
        self._conn.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA busy_timeout = 15000")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        with self._lock, self._conn:
            self._conn.executescript(_SCHEMA)
        self._audit_writes = 0

    # -- idempotency --------------------------------------------------------
    def begin(
        self,
        scope: str,
        key: str,
        method: str,
        path: str,
        fingerprint: str,
        *,
        now: float | None = None,
        timeout_seconds: int = 120,
    ) -> dict[str, Any]:
        """Reserve ``key`` or describe why it cannot be used.

        Returns ``{"action": "proceed" | "replay" | "conflict" |
        "in_progress" | "failed", "row": ...}``.
        """

        stamp = time.time() if now is None else float(now)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO ops_idempotency (
                    scope, key, method, path, fingerprint, state,
                    response_headers, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'in_progress', '[]', ?, ?)
                """,
                (scope, key, method, path, fingerprint, stamp, stamp),
            )
            inserted = cur.rowcount == 1
            self._conn.commit()
            if inserted:
                return {"action": "proceed", "row": None}
            row = self._conn.execute(
                "SELECT * FROM ops_idempotency "
                "WHERE scope = ? AND key = ? AND method = ? AND path = ?",
                (scope, key, method, path),
            ).fetchone()

        record = _row_dict(row)
        if record is None:  # pragma: no cover - the row was inserted above
            return {"action": "proceed", "row": None}
        if record["fingerprint"] != fingerprint:
            return {"action": "conflict", "row": record}
        if record["state"] == "completed":
            return {"action": "replay", "row": record}
        if record["state"] == "failed":
            return {"action": "failed", "row": record}
        age = stamp - float(record["updated_at"])
        if age > float(timeout_seconds):
            return {"action": "in_progress", "row": record, "stale": True}
        return {"action": "in_progress", "row": record, "stale": False}

    def complete(
        self,
        scope: str,
        key: str,
        method: str,
        path: str,
        *,
        status_code: int,
        content_type: str | None,
        headers: Sequence[tuple[str, str]],
        body: bytes | None,
        now: float | None = None,
    ) -> None:
        stamp = time.time() if now is None else float(now)
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE ops_idempotency SET
                    state = 'completed',
                    status_code = ?,
                    content_type = ?,
                    response_headers = ?,
                    response_body = ?,
                    updated_at = ?
                WHERE scope = ? AND key = ? AND method = ? AND path = ?
                  AND state = 'in_progress'
                """,
                (
                    int(status_code),
                    content_type,
                    json.dumps(list(headers), separators=(",", ":")),
                    sqlite3.Binary(body) if body is not None else None,
                    stamp,
                    scope,
                    key,
                    method,
                    path,
                ),
            )

    def fail(
        self,
        scope: str,
        key: str,
        method: str,
        path: str,
        *,
        now: float | None = None,
    ) -> None:
        stamp = time.time() if now is None else float(now)
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE ops_idempotency SET state = 'failed', updated_at = ?
                WHERE scope = ? AND key = ? AND method = ? AND path = ?
                  AND state = 'in_progress'
                """,
                (stamp, scope, key, method, path),
            )

    def purge_expired(
        self, *, ttl_hours: int = 24, now: float | None = None
    ) -> int:
        stamp = time.time() if now is None else float(now)
        cutoff = stamp - float(ttl_hours) * 3600.0
        with self._lock, self._conn:
            cur = self._conn.execute(
                "DELETE FROM ops_idempotency WHERE updated_at < ?", (cutoff,)
            )
            return cur.rowcount

    # -- audit --------------------------------------------------------------
    def record_audit(
        self,
        *,
        action: str,
        method: str,
        path: str,
        status: int,
        outcome: str,
        request_id: str | None = None,
        actor: str | None = None,
        actor_type: str | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
        detail: Mapping[str, Any] | None = None,
        epoch: float | None = None,
        max_rows: int = 20_000,
    ) -> None:
        stamp = time.time() if epoch is None else float(epoch)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO audit_events (
                    ts, epoch, request_id, actor, actor_type, action, method,
                    path, status, outcome, ip, user_agent, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(stamp)) + "Z",
                    stamp,
                    request_id,
                    actor,
                    actor_type,
                    action,
                    method,
                    path,
                    int(status),
                    outcome,
                    ip,
                    (user_agent or "")[:300] or None,
                    json.dumps(dict(detail), separators=(",", ":"), default=str)
                    if detail
                    else None,
                ),
            )
            self._audit_writes += 1
            if max_rows > 0 and self._audit_writes % 256 == 0:
                self._conn.execute(
                    "DELETE FROM audit_events WHERE id NOT IN "
                    "(SELECT id FROM audit_events ORDER BY id DESC LIMIT ?)",
                    (int(max_rows),),
                )

    def list_audit(
        self,
        *,
        limit: int = 100,
        action: str | None = None,
        request_id: str | None = None,
        since: float | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if action:
            clauses.append("action = ?")
            params.append(action)
        if request_id:
            clauses.append("request_id = ?")
            params.append(request_id)
        if since is not None:
            clauses.append("epoch >= ?")
            params.append(float(since))
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        sql = (
            f"SELECT * FROM audit_events {where}"
            "ORDER BY id DESC LIMIT ?"
        )
        params.append(max(1, min(int(limit), 1000)))
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        events: list[dict[str, Any]] = []
        for row in rows:
            event = dict(row)
            if event.get("detail"):
                try:
                    event["detail"] = json.loads(event["detail"])
                except (TypeError, ValueError):
                    pass
            events.append(event)
        return events

    def count_audit(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM audit_events").fetchone()
        return int(row["n"]) if row else 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()


# ------------------------------------------------------------------- rate limit
@dataclass(slots=True)
class RateDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int
    reset_at: int

    def headers(self) -> dict[str, str]:
        return {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(max(0, self.remaining)),
            "X-RateLimit-Reset": str(self.reset_at),
        }


class _TokenBucketLimiter:
    """In-process token bucket, one bucket per rate key.

    ``rpm`` tokens of capacity, refilled at ``rpm / 60`` per second. A new key
    starts full, so a burst up to one minute's budget is allowed.
    """

    def __init__(self, rpm: int) -> None:
        self.rpm = max(0, int(rpm))
        self.rate = self.rpm / 60.0 if self.rpm else 0.0
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()
        self._checks = 0

    def check(self, key: str, rpm: int | None = None) -> RateDecision:
        limit = self.rpm if rpm is None else max(0, int(rpm))
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(key, (float(limit), now))
            if limit > 0:
                tokens = min(float(limit), tokens + max(0.0, now - last) * self.rate)
            if tokens >= 1.0:
                tokens -= 1.0
                allowed = True
                retry_after = 0
            else:
                allowed = False
                refill = self.rate or (float(limit) / 60.0)
                retry_after = max(1, int(math.ceil((1.0 - tokens) / refill)))
            self._buckets[key] = (tokens, now)

            self._checks += 1
            if self._checks % 256 == 0:
                cutoff = now - 900.0
                self._buckets = {
                    bucket_key: value
                    for bucket_key, value in self._buckets.items()
                    if value[1] >= cutoff
                }

        seconds_to_full = (
            (float(limit) - tokens) / self.rate if self.rate > 0 else 0.0
        )
        return RateDecision(
            allowed=allowed,
            limit=limit,
            remaining=int(tokens),
            retry_after=retry_after,
            reset_at=int(time.time() + max(0.0, seconds_to_full)),
        )


# -------------------------------------------------------------------- helpers
class _BodyTooLarge(Exception):
    pass


def _hash(value: str | bytes) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")


def _client_ip(scope: Mapping[str, Any], headers: Headers, trust_proxy: bool) -> str:
    if trust_proxy:
        forwarded = headers.get("x-forwarded-for")
        if forwarded:
            first = forwarded.split(",", 1)[0].strip()
            if first:
                return first
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client:
        return str(client[0])
    return "unknown"


def _actor(headers: Headers) -> tuple[str | None, str]:
    if headers.get("x-admin-token"):
        # The admin token itself is never logged or hashed into an id.
        return "admin", "admin"
    authorization = headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if token:
            return f"token:{_hash(token)[:16]}", "bearer"
    dev_payer = (headers.get("x-dev-payer") or "").strip()
    if dev_payer:
        return dev_payer, "dev_payer"
    return None, "anonymous"


def _idempotency_scope(headers: Headers, ip: str) -> str:
    authorization = headers.get("authorization")
    if authorization:
        return f"auth:{_hash(authorization)[:32]}"
    dev_payer = (headers.get("x-dev-payer") or "").strip()
    if dev_payer:
        return f"payer:{dev_payer}"
    return f"ip:{ip}"


def _should_audit(method: str, path: str) -> bool:
    if path.startswith("/v1/admin"):
        return True
    if method.upper() == "POST":
        return path == "/v1/payouts" or path.startswith("/v1/payouts/") or path == "/v1/desk/fill"
    return False


def _audit_action(method: str, path: str) -> str:
    if path.startswith("/v1/admin"):
        suffix = path[len("/v1/admin") :].strip("/").replace("/", ".")
        return f"admin.{suffix}" if suffix else "admin.root"
    if path == "/v1/payouts":
        return "money.payout.create"
    if path == "/v1/payouts/batch":
        return "money.payout.batch"
    if path.startswith("/v1/payouts/") and path.rstrip("/").endswith("/submit"):
        return "money.payout.submit"
    if path == "/v1/desk/fill":
        return "money.desk.fill"
    return f"{method.lower()}{path.replace('/', '.')}"


def _outcome(status: int) -> str:
    if status < 400:
        return "ok"
    if status in (401, 403, 429):
        return "denied"
    return "error"


class OpsMiddleware:
    """Pure-ASGI middleware combining observability and money-safe guards."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        store: OpsStore | None = None,
        settings: OpsSettings | None = None,
    ) -> None:
        self.app = app
        self.settings = settings or OpsSettings.from_env()
        self.store = store or OpsStore(self.settings.db_path)
        self.limiter = _TokenBucketLimiter(self.settings.rate_limit_rpm)
        self.logger = get_logger("nairarail.access")
        try:
            self.store.purge_expired(ttl_hours=self.settings.idempotency_ttl_hours)
        except Exception as exc:  # pragma: no cover - a locked DB must not stop startup
            log_event(
                get_logger("nairarail.ops"),
                "idempotency.purge_failed",
                level=logging.WARNING,
                error=type(exc).__name__,
            )

    # ------------------------------------------------------------------ entry
    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[Any]],
        send: Callable[[Any], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        settings = self.settings
        headers = Headers(scope=scope)
        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))
        ip = _client_ip(scope, headers, settings.trust_proxy)
        request_id = self._request_id(headers)
        actor, actor_type = _actor(headers)
        user_agent = headers.get("user-agent")

        state = scope.get("state")
        if not isinstance(state, dict):
            state = {}
            scope["state"] = state
        state["request_id"] = request_id
        state["ops_store"] = self.store

        started = time.perf_counter()
        rate_headers: dict[str, str] = {}

        # ---- rate limit ---------------------------------------------------
        if (
            settings.rate_limit_rpm > 0
            and method != "OPTIONS"
            and not self._rate_exempt(path)
        ):
            rate_key = self._rate_key(actor, actor_type, ip)
            decision = self.limiter.check(rate_key, settings.rate_limit_rpm)
            rate_headers = decision.headers()
            if not decision.allowed:
                await self._send_json(
                    send,
                    429,
                    {
                        "ok": False,
                        "code": "RATE_LIMITED",
                        "message": "too many requests; retry after the window refills",
                        "detail": {
                            "limit_rpm": decision.limit,
                            "retry_after_seconds": decision.retry_after,
                        },
                    },
                    request_id,
                    headers={**rate_headers, "Retry-After": str(decision.retry_after)},
                )
                self._finish(
                    request_id=request_id,
                    method=method,
                    path=path,
                    status=429,
                    started=started,
                    ip=ip,
                    actor=actor,
                    actor_type=actor_type,
                    user_agent=user_agent,
                    bytes_sent=0,
                    detail={"rate_limited": True},
                )
                return

        # ---- idempotency --------------------------------------------------
        idem_ctx: tuple[str, str, str, str] | None = None
        idem_detail: dict[str, Any] | None = None
        body = b""

        if self._is_idempotent(method, path):
            raw_key = (headers.get("idempotency-key") or "").strip()
            if raw_key:
                if not _IDEMPOTENCY_KEY_RE.match(raw_key):
                    await self._reject(
                        send,
                        400,
                        "VALIDATION",
                        "Idempotency-Key must be 1-255 printable ASCII characters",
                        request_id,
                        rate_headers,
                        started=started,
                        method=method,
                        path=path,
                        ip=ip,
                        actor=actor,
                        actor_type=actor_type,
                        user_agent=user_agent,
                    )
                    return
                try:
                    body = await self._read_body(receive, settings.max_body_bytes)
                except _BodyTooLarge:
                    await self._reject(
                        send,
                        413,
                        "VALIDATION",
                        "request body is too large",
                        request_id,
                        rate_headers,
                        started=started,
                        method=method,
                        path=path,
                        ip=ip,
                        actor=actor,
                        actor_type=actor_type,
                        user_agent=user_agent,
                    )
                    return
                receive = self._replay_receive(body)

                idem_scope = _idempotency_scope(headers, ip)
                fingerprint = _hash(f"{method}\n{path}\n".encode("utf-8") + body)
                decision = self.store.begin(
                    idem_scope,
                    raw_key,
                    method,
                    path,
                    fingerprint,
                    timeout_seconds=settings.idempotency_timeout_seconds,
                )
                action = decision["action"]

                if action == "replay":
                    replayed_status, replayed_bytes = await self._replay(
                        send, decision["row"], request_id, rate_headers
                    )
                    self._finish(
                        request_id=request_id,
                        method=method,
                        path=path,
                        status=replayed_status,
                        started=started,
                        ip=ip,
                        actor=actor,
                        actor_type=actor_type,
                        user_agent=user_agent,
                        bytes_sent=replayed_bytes,
                        detail={"idempotency_key": raw_key, "replayed": True},
                    )
                    return

                if action in {"conflict", "failed", "in_progress"}:
                    if action == "conflict":
                        status = 409
                        code = "VALIDATION"
                        message = (
                            "Idempotency-Key was reused with a different request body"
                        )
                    else:
                        status = 409
                        code = "UNKNOWN_OUTCOME"
                        message = (
                            "a previous attempt with this Idempotency-Key did not "
                            "complete; reconcile it before retrying"
                            if action == "failed" or decision.get("stale")
                            else "a request with this Idempotency-Key is still in progress"
                        )
                    await self._reject(
                        send,
                        status,
                        code,
                        message,
                        request_id,
                        rate_headers,
                        started=started,
                        method=method,
                        path=path,
                        ip=ip,
                        actor=actor,
                        actor_type=actor_type,
                        user_agent=user_agent,
                        detail={"idempotency_key": raw_key},
                    )
                    return

                idem_ctx = (idem_scope, raw_key, method, path)
                idem_detail = {"idempotency_key": raw_key}

        # ---- downstream ---------------------------------------------------
        status_box: dict[str, Any] = {"status": 0, "bytes": 0}
        buffer = bytearray() if idem_ctx is not None else None
        too_large = False
        stored_headers: list[tuple[str, str]] = []

        async def wrapped_send(message: MutableMapping[str, Any]) -> None:
            nonlocal too_large, stored_headers
            message_type = message.get("type")
            if message_type == "http.response.start":
                status_box["status"] = int(message.get("status", 500))
                mutable = MutableHeaders(scope=message)
                mutable["X-Request-Id"] = request_id
                for name, value in rate_headers.items():
                    mutable[name] = value
                if idem_ctx is not None:
                    stored_headers = [
                        (name, mutable[name])
                        for name in _STORED_HEADERS
                        if mutable.get(name)
                    ]
                await send(message)
                return

            if message_type == "http.response.body":
                chunk = message.get("body", b"") or b""
                status_box["bytes"] += len(chunk)
                if buffer is not None:
                    if len(buffer) + len(chunk) <= settings.max_response_bytes:
                        buffer.extend(chunk)
                    else:
                        too_large = True
                if not message.get("more_body", False) and idem_ctx is not None:
                    self._store_completed(
                        idem_ctx,
                        status=status_box["status"],
                        headers=stored_headers,
                        body=None if too_large else bytes(buffer),
                    )
                await send(message)
                return

            await send(message)

        try:
            await self.app(scope, receive, wrapped_send)
        except BaseException:
            if idem_ctx is not None:
                try:
                    self.store.fail(*idem_ctx)
                except Exception:  # pragma: no cover - never mask the real error
                    pass
            self._finish(
                request_id=request_id,
                method=method,
                path=path,
                status=500,
                started=started,
                ip=ip,
                actor=actor,
                actor_type=actor_type,
                user_agent=user_agent,
                bytes_sent=int(status_box["bytes"]),
                detail=idem_detail,
                failed=True,
            )
            raise

        status = int(status_box["status"] or 500)
        # An idempotent response larger than the storage cap cannot be replayed.
        # The client sees the real response; a later retry is told to reconcile.
        self._finish(
            request_id=request_id,
            method=method,
            path=path,
            status=status,
            started=started,
            ip=ip,
            actor=actor,
            actor_type=actor_type,
            user_agent=user_agent,
            bytes_sent=int(status_box["bytes"]),
            detail=idem_detail,
        )

    # ------------------------------------------------------------- internals
    @staticmethod
    def _rate_exempt(path: str) -> bool:
        return path in _RATE_EXEMPT_PATHS or path.startswith(_RATE_EXEMPT_PREFIXES)

    @staticmethod
    def _rate_key(actor: str | None, actor_type: str, ip: str) -> str:
        if actor_type == "admin":
            return "admin"
        if actor_type == "bearer" and actor:
            return actor
        if actor_type == "dev_payer" and actor:
            return f"wallet:{actor}"
        return f"ip:{ip}"

    @staticmethod
    def _is_idempotent(method: str, path: str) -> bool:
        return method == "POST" and path.rstrip("/") in _IDEMPOTENT_PATHS

    @staticmethod
    def _request_id(headers: Headers) -> str:
        candidate = headers.get("x-request-id") or headers.get("x-correlation-id") or ""
        if _REQUEST_ID_RE.match(candidate):
            return candidate
        return f"req_{uuid.uuid4().hex}"

    async def _read_body(
        self, receive: Callable[[], Awaitable[Any]], limit: int
    ) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if not isinstance(message, Mapping) or message.get("type") != "http.request":
                break
            chunk = message.get("body", b"") or b""
            total += len(chunk)
            if total > limit:
                raise _BodyTooLarge
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        return b"".join(chunks)

    @staticmethod
    def _replay_receive(body: bytes) -> Callable[[], Awaitable[Any]]:
        sent = False

        async def replay() -> Mapping[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        return replay

    def _store_completed(
        self,
        ctx: tuple[str, str, str, str],
        *,
        status: int,
        headers: Sequence[tuple[str, str]],
        body: bytes | None,
    ) -> None:
        scope, key, method, path = ctx
        content_type = None
        for name, value in headers:
            if name.lower() == "content-type":
                content_type = value
                break
        try:
            self.store.complete(
                scope,
                key,
                method,
                path,
                status_code=status,
                content_type=content_type,
                headers=headers,
                body=body,
            )
        except Exception as exc:  # pragma: no cover - DB failure must not eat a response
            log_event(
                get_logger("nairarail.ops"),
                "idempotency.store_failed",
                level=logging.ERROR,
                error=type(exc).__name__,
            )
            try:
                self.store.fail(scope, key, method, path)
            except Exception:
                pass

    async def _replay(
        self,
        send: Callable[[Any], Awaitable[None]],
        row: Mapping[str, Any],
        request_id: str,
        rate_headers: Mapping[str, str],
    ) -> tuple[int, int]:
        body = row.get("response_body")
        if body is None:
            # Too large to store, or a corrupted row: do not invent a response.
            size = await self._send_json(
                send,
                409,
                {
                    "ok": False,
                    "code": "UNKNOWN_OUTCOME",
                    "message": (
                        "the stored response for this Idempotency-Key is no longer "
                        "available; reconcile before retrying"
                    ),
                },
                request_id,
                headers=dict(rate_headers),
            )
            return 409, size

        if isinstance(body, memoryview):
            body = body.tobytes()
        elif not isinstance(body, bytes):
            body = bytes(body)

        try:
            stored = json.loads(row.get("response_headers") or "[]")
        except (TypeError, ValueError):
            stored = []

        headers: list[tuple[bytes, bytes]] = []
        for item in stored:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                headers.append((str(item[0]).encode("latin-1"), str(item[1]).encode("latin-1")))
        headers.append((b"content-length", str(len(body)).encode("ascii")))
        headers.append((b"x-request-id", request_id.encode("ascii")))
        headers.append((b"idempotency-replayed", b"true"))
        for name, value in rate_headers.items():
            headers.append((name.encode("ascii"), str(value).encode("ascii")))

        await send(
            {
                "type": "http.response.start",
                "status": int(row.get("status_code") or 500),
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})
        return int(row.get("status_code") or 500), len(body)

    async def _send_json(
        self,
        send: Callable[[Any], Awaitable[None]],
        status: int,
        payload: Mapping[str, Any],
        request_id: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> int:
        body = _json_bytes(payload)
        raw_headers: list[tuple[bytes, bytes]] = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"x-request-id", request_id.encode("ascii")),
        ]
        for name, value in (headers or {}).items():
            raw_headers.append((name.encode("ascii"), str(value).encode("latin-1")))
        await send(
            {"type": "http.response.start", "status": int(status), "headers": raw_headers}
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})
        return len(body)

    async def _reject(
        self,
        send: Callable[[Any], Awaitable[None]],
        status: int,
        code: str,
        message: str,
        request_id: str,
        rate_headers: Mapping[str, str],
        *,
        started: float,
        method: str,
        path: str,
        ip: str,
        actor: str | None,
        actor_type: str,
        user_agent: str | None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        size = await self._send_json(
            send,
            status,
            {"ok": False, "code": code, "message": message, "detail": dict(detail or {})},
            request_id,
            headers=rate_headers,
        )
        self._finish(
            request_id=request_id,
            method=method,
            path=path,
            status=status,
            started=started,
            ip=ip,
            actor=actor,
            actor_type=actor_type,
            user_agent=user_agent,
            bytes_sent=size,
            detail=detail,
        )

    def _finish(
        self,
        *,
        request_id: str,
        method: str,
        path: str,
        status: int,
        started: float,
        ip: str,
        actor: str | None,
        actor_type: str,
        user_agent: str | None,
        bytes_sent: int,
        detail: Mapping[str, Any] | None = None,
        failed: bool = False,
    ) -> None:
        duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
        if failed:
            level = logging.ERROR
        elif status >= 500:
            level = logging.ERROR
        elif status >= 400:
            level = logging.WARNING
        else:
            level = logging.INFO

        log_event(
            self.logger,
            "http.request",
            level=level,
            request_id=request_id,
            method=method,
            path=path,
            status=status,
            duration_ms=duration_ms,
            ip=ip,
            actor=actor,
            actor_type=actor_type,
            user_agent=(user_agent or "")[:200] or None,
            bytes=bytes_sent,
        )

        if not _should_audit(method, path):
            return
        try:
            self.store.record_audit(
                action=_audit_action(method, path),
                method=method,
                path=path,
                status=status,
                outcome=_outcome(status),
                request_id=request_id,
                actor=actor,
                actor_type=actor_type,
                ip=ip,
                user_agent=user_agent,
                detail=detail,
                max_rows=self.settings.audit_max_rows,
            )
        except Exception as exc:  # pragma: no cover - audit must not break the request
            log_event(
                get_logger("nairarail.ops"),
                "audit.write_failed",
                level=logging.ERROR,
                error=type(exc).__name__,
            )


def install_ops_middleware(
    app: Any,
    *,
    store: OpsStore | None = None,
    settings: OpsSettings | None = None,
) -> OpsStore:
    """Install :class:`OpsMiddleware` on ``app`` and return the store used.

    Idempotent: a second call on the same app returns the existing store.
    """

    existing = getattr(app.state, "ops_store", None)
    if existing is not None and getattr(app.state, "ops_installed", False):
        return existing
    resolved = settings or OpsSettings.from_env()
    ops_store = store or OpsStore(resolved.db_path)
    app.add_middleware(OpsMiddleware, store=ops_store, settings=resolved)
    app.state.ops_store = ops_store
    app.state.ops_settings = resolved
    app.state.ops_installed = True
    return ops_store


__all__ = [
    "DEFAULT_DB",
    "OpsMiddleware",
    "OpsSettings",
    "OpsStore",
    "RateDecision",
    "install_ops_middleware",
]

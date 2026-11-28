"""FastAPI routes for the wallet link flow.

    POST /v1/link/code    bot-authenticated; create a single-use code
    GET  /v1/link/status  ?code= -> linked / wallet / expired / used
    POST /v1/link/verify  signed message -> bind telegram_user_id to wallet
    GET  /link?code=      mobile HTML page (Phantom / Solflare)

The orchestrator mounts this with ``install(app)``. ``router`` is exported too,
for a host that prefers ``app.include_router(router)``.

Auth is ``X-Bot-Token`` compared in constant time against
``NR_BOT_INTERNAL_TOKEN``. If the variable is absent or empty every code
request is refused with ``503 NOT_CONFIGURED`` -- an empty server value never
matches an empty header. The token is never logged or echoed.
"""

from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse

from . import page
from .service import (
    CODE_LENGTH,
    CODE_RE,
    DEFAULT_TTL_SECONDS,
    LinkError,
    LinkService,
    bot_username_from_env,
)
from .store import LinkStore, get_store

router = APIRouter(tags=["link"])

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


def _service(request: Request) -> LinkService:
    service = getattr(request.app.state, "link_service", None)
    if service is None:
        service = LinkService(get_store())
        request.app.state.link_service = service
    return service


def _error_response(exc: LinkError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status,
        content=exc.as_dict(),
        headers=SECURITY_HEADERS,
    )


def _ok(payload: dict[str, Any], status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=payload, headers=SECURITY_HEADERS)


def _body_mapping(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise LinkError("VALIDATION", "Request body must be a JSON object.")
    return body


def _html_headers(api_base: str) -> dict[str, str]:
    headers = dict(SECURITY_HEADERS)
    connect = "'self'"
    try:
        from urllib.parse import urlsplit

        parts = urlsplit(api_base)
        if parts.scheme in {"http", "https"} and parts.netloc:
            connect = f"'self' {parts.scheme}://{parts.netloc}"
    except ValueError:  # pragma: no cover - malformed env value
        pass
    headers["Content-Security-Policy"] = (
        "default-src 'none'; "
        "script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline'; "
        "img-src data:; "
        f"connect-src {connect}; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )
    return headers


# ------------------------------------------------------------------ JSON routes
@router.post("/v1/link/code")
def create_link_code(request: Request, body: Any = Body(default=None)) -> JSONResponse:
    try:
        service = _service(request)
        service.require_bot(request.headers.get("X-Bot-Token"))
        data = _body_mapping(body)
        if "telegram_user_id" not in data:
            raise LinkError("VALIDATION", "telegram_user_id is required.")
        return _ok(service.create_code(data["telegram_user_id"]))
    except LinkError as exc:
        return _error_response(exc)


@router.get("/v1/link/status")
def link_status(request: Request, code: str | None = None) -> JSONResponse:
    try:
        return _ok(_service(request).status(code))
    except LinkError as exc:
        return _error_response(exc)


@router.post("/v1/link/verify")
def link_verify(request: Request, body: Any = Body(default=None)) -> JSONResponse:
    try:
        data = _body_mapping(body)
        missing = [
            key
            for key in ("code", "wallet", "message", "signature")
            if not isinstance(data.get(key), str) or not data.get(key).strip()
        ]
        if missing:
            raise LinkError(
                "VALIDATION", "Missing fields: " + ", ".join(sorted(missing)) + "."
            )
        limits = {"code": 16, "wallet": 64, "message": 4096, "signature": 512}
        for key, limit in limits.items():
            if len(data[key]) > limit:
                raise LinkError("VALIDATION", f"{key} is too long.")
        result = _service(request).verify(
            data["code"], data["wallet"], data["message"], data["signature"]
        )
        return _ok(result)
    except LinkError as exc:
        return _error_response(exc)


# -------------------------------------------------------------------- HTML page
@router.get("/link", response_class=HTMLResponse, include_in_schema=False)
def link_page(request: Request, code: str | None = None) -> HTMLResponse:
    service = _service(request)
    bot_username = bot_username_from_env()
    headers = _html_headers(service.public_url())

    value = (code or "").strip()
    if not value or not CODE_RE.match(value):
        return HTMLResponse(
            page.render_error_page(
                title="Link not valid",
                message=(
                    "Open the link the Telegram bot sent you. A link code is 6-8 "
                    "letters and numbers and expires after 10 minutes."
                ),
                bot_username=bot_username,
            ),
            status_code=400,
            headers=headers,
        )

    return HTMLResponse(
        page.render_link_page(
            code=value.upper(),
            api_base=service.public_url(),
            bot_username=bot_username,
        ),
        status_code=200,
        headers=headers,
    )


# ----------------------------------------------------------------------- mount
def install(
    app: Any,
    *,
    store: LinkStore | None = None,
    bot_token: str | None = None,
    public_url: str | None = None,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    clock: Callable[[], float] | None = None,
    code_length: int = CODE_LENGTH,
) -> LinkService:
    """Attach the link router and service to ``app`` exactly once.

    Returns the service so a caller (or a test) can inspect or reuse it.
    """

    existing = getattr(app.state, "link_service", None)
    if getattr(app.state, "link_mounted", False) and existing is not None:
        return existing

    link_store = store if store is not None else get_store()
    service = LinkService(
        link_store,
        bot_token=bot_token,
        public_url=public_url,
        ttl_seconds=ttl_seconds,
        clock=clock,
        code_length=code_length,
    )
    app.state.link_store = link_store
    app.state.link_service = service
    app.include_router(router)
    app.state.link_mounted = True
    return service


__all__ = ["SECURITY_HEADERS", "install", "router"]

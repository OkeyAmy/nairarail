"""FastAPI application factory and HTTP entry point.

Run with::

    uvicorn backend.api.app:app

or::

    python -m backend.api.app
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import Config, load_config
from ..core.auth import AuthService
from ..core.errors import (
    AUTH,
    CHAIN_ERROR,
    CHAIN_UNAVAILABLE,
    NOT_FOUND,
    REDEMPTION_COMING_SOON,
    VALIDATION,
    NairaError,
)
from ..core.ports import ChainPort, DeskPort, default_chain_port, default_desk_port
from ..core.store import Store
from . import routes_core, routes_desk, routes_money
from .schemas import ErrorModel

logger = logging.getLogger("nairarail.api")

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorModel},
    401: {"model": ErrorModel},
    403: {"model": ErrorModel},
    404: {"model": ErrorModel},
    409: {"model": ErrorModel},
    422: {"model": ErrorModel},
    502: {"model": ErrorModel},
    503: {"model": ErrorModel},
}


def _error_response(status: int, code: str, message: str, detail: Any = None) -> JSONResponse:
    payload: dict[str, Any] = {"ok": False, "code": code, "message": message}
    if detail is not None:
        payload["detail"] = detail
    return JSONResponse(status_code=status, content=payload)


def _mount_optional(app: FastAPI, module_name: str, attr: str = "router") -> None:
    """Mount B5's routers when they exist; stay runnable while they are built."""

    try:
        module = __import__(module_name, fromlist=[attr])
    except Exception as exc:  # noqa: BLE001 - optional dependency by contract
        app.state.optional_router_errors[module_name] = type(exc).__name__
        return
    router = getattr(module, attr, None)
    if router is None:
        app.state.optional_router_errors[module_name] = "missing router"
        return
    try:
        app.include_router(router)
    except Exception as exc:  # noqa: BLE001
        app.state.optional_router_errors[module_name] = type(exc).__name__


def _install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(NairaError)
    async def naira_error_handler(_request: Request, exc: NairaError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content=exc.to_payload())

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        detail = [
            {
                "loc": list(error.get("loc", ())),
                "msg": str(error.get("msg", "invalid value")),
                "type": str(error.get("type", "value_error")),
            }
            for error in exc.errors()
        ]
        return _error_response(422, VALIDATION, "request validation failed", detail)

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = {
            401: AUTH,
            403: AUTH,
            404: NOT_FOUND,
            405: VALIDATION,
            409: VALIDATION,
            422: VALIDATION,
            501: REDEMPTION_COMING_SOON,
            502: CHAIN_ERROR,
            503: CHAIN_UNAVAILABLE,
        }.get(exc.status_code, VALIDATION)
        message = exc.detail if isinstance(exc.detail, str) else "request failed"
        return _error_response(exc.status_code, code, message)

    @app.exception_handler(Exception)
    async def unhandled_error_handler(
        _request: Request, exc: Exception
    ) -> JSONResponse:
        # Log locally, never to the client: no stack traces in responses.
        logger.exception("unhandled API error: %s", type(exc).__name__)
        return _error_response(500, CHAIN_ERROR, "internal server error")


def create_app(
    config: Config | None = None,
    *,
    store: Store | None = None,
    desk: DeskPort | None = None,
    chain: ChainPort | None = None,
    mount_optional: bool = True,
) -> FastAPI:
    app_config = config or load_config()
    app_store = store or Store(app_config.db)

    app = FastAPI(
        title="NairaRail",
        version=app_config.version,
        description=(
            "USDC in, naira out on Solana devnet. Quote, fill both legs in one "
            "transaction, and verify the receipt."
        ),
        responses=ERROR_RESPONSES,
    )
    app.state.optional_router_errors = {}
    app.state.config = app_config
    app.state.store = app_store
    app.state.auth = AuthService(app_store, app_config)
    app.state.desk = desk if desk is not None else default_desk_port(app_config)
    app.state.chain = chain if chain is not None else default_chain_port(app_config)

    origins = list(app_config.cors_origins) or ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
    )

    _install_exception_handlers(app)

    app.include_router(routes_core.router)
    app.include_router(routes_money.router)
    app.include_router(routes_desk.router)

    if mount_optional:
        # B5 owns these; both are optional so B1 stays runnable on its own.
        _mount_optional(app, "backend.public")
        _mount_optional(app, "backend.console")

    @app.get("/", include_in_schema=False)
    def root() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "nairarail",
            "cluster": app_config.cluster,
            "docs": "/docs",
            "health": "/health",
        }

    return app


_default_app: FastAPI | None = None


def get_app() -> FastAPI:
    """Build (once) the default application used by ``uvicorn ...:app``."""

    global _default_app
    if _default_app is None:
        _default_app = create_app()
    return _default_app


def __getattr__(name: str) -> Any:
    if name == "app":
        return get_app()
    raise AttributeError(name)


if __name__ == "__main__":  # pragma: no cover - operational entry point
    import uvicorn

    runtime = load_config()
    uvicorn.run(
        "backend.api.app:app",
        host=runtime.api_host,
        port=runtime.api_port,
        reload=False,
    )


__all__ = ["app", "create_app", "get_app"]

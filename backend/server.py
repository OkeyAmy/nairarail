"""ASGI entry point for the composed NairaRail API.

    uvicorn backend.server:app

``backend.api.app:app`` is B1's FastAPI application. This module adds the ops
middleware and the admin router without editing anything under ``backend/api``.
If B1's module is missing (parallel build, or a broken optional import) the
process still starts in a typed degraded mode: ``/health`` and the admin routes
answer, and every other ``/v1`` route returns a ``503`` JSON error.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from . import __version__
from .admin.router import router as admin_router
from .config import load_config
from .ops.logging import configure_logging, get_logger, log_event
from .ops.middleware import OpsSettings, OpsStore, install_ops_middleware

_log = get_logger("nairarail.server")


def _fallback_app() -> FastAPI:
    """A minimal FastAPI app used when the API layer cannot be imported."""

    app = FastAPI(
        title="NairaRail API (degraded)",
        version=__version__,
        docs_url=None,
        redoc_url=None,
    )
    app.state.degraded_api = True

    @app.get("/health", include_in_schema=False)
    def health() -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "code": "CHAIN_UNAVAILABLE",
                "message": "API layer is not available in this process",
                "detail": {"component": "api", "version": __version__},
            },
        )

    return app


def _load_api_app() -> FastAPI:
    try:
        from .api.app import app as api_app  # type: ignore[import-not-found]
    except Exception as exc:  # ImportError, SyntaxError, a broken transitive import
        log_event(
            _log,
            "api.import_failed",
            level=30,
            error=type(exc).__name__,
            reason=str(exc)[:300],
        )
        return _fallback_app()

    if not isinstance(api_app, FastAPI) or not hasattr(api_app, "include_router"):
        log_event(
            _log,
            "api.unsupported_app",
            level=30,
            type=type(api_app).__name__,
        )
        return _fallback_app()
    return api_app


def create_app(
    *,
    api_app: FastAPI | None = None,
    ops_store: OpsStore | None = None,
    ops_settings: OpsSettings | None = None,
) -> FastAPI:
    """Compose the API with ops middleware and admin routes.

    Passing ``api_app`` is for integration tests. The default path imports B1's
    app lazily and degrades instead of crashing when it is not available.
    """

    app = api_app if api_app is not None else _load_api_app()
    settings = ops_settings or OpsSettings.from_env()

    configure_logging(settings.log_level)

    if not hasattr(app.state, "config"):
        try:
            app.state.config = load_config()
        except Exception as exc:
            log_event(
                _log,
                "config.load_failed",
                level=30,
                error=type(exc).__name__,
            )

    install_ops_middleware(app, store=ops_store, settings=settings)

    if not getattr(app.state, "admin_mounted", False):
        app.include_router(admin_router)
        app.state.admin_mounted = True

    # Optional product routers: mount when present, degrade if a build is partial.
    if not getattr(app.state, "link_mounted", False):
        try:
            from .link import install as install_link  # type: ignore[import-not-found]

            install_link(app)
            app.state.link_mounted = True
        except Exception as exc:  # noqa: BLE001 - optional surface
            log_event(
                _log,
                "link.mount_failed",
                level=30,
                error=type(exc).__name__,
                reason=str(exc)[:300],
            )

    if not getattr(app.state, "webapp_mounted", False):
        try:
            from .webapp import install as install_webapp  # type: ignore[import-not-found]

            install_webapp(app)
            app.state.webapp_mounted = True
        except Exception as exc:  # noqa: BLE001 - optional surface
            log_event(
                _log,
                "webapp.mount_failed",
                level=30,
                error=type(exc).__name__,
                reason=str(exc)[:300],
            )

    if not getattr(app.state, "chat_mounted", False):
        try:
            from .chat import install as install_chat  # type: ignore[import-not-found]

            install_chat(app)
            app.state.chat_mounted = True
        except Exception as exc:  # noqa: BLE001 - optional surface
            log_event(
                _log,
                "chat.mount_failed",
                level=30,
                error=type(exc).__name__,
                reason=str(exc)[:300],
            )

    if getattr(app.state, "degraded_api", False) and not getattr(
        app.state, "degraded_routes", False
    ):

        @app.api_route(
            "/v1/{path:path}",
            methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            include_in_schema=False,
        )
        def degraded(path: str) -> JSONResponse:
            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "code": "CHAIN_UNAVAILABLE",
                    "message": "API layer is not available in this process",
                    "detail": {"component": "api", "path": path},
                },
            )

        app.state.degraded_routes = True

    log_event(
        _log,
        "server.ready",
        cluster=getattr(getattr(app.state, "config", None), "cluster", None),
        version=__version__,
        degraded=bool(getattr(app.state, "degraded_api", False)),
        rate_limit_rpm=settings.rate_limit_rpm,
    )
    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover - convenience only
    import uvicorn

    uvicorn.run(
        "backend.server:app",
        host=os.environ.get("NR_API_HOST", "127.0.0.1"),
        port=int(os.environ.get("NR_API_PORT", "8790")),
        reload=False,
    )


__all__: list[Any] = ["app", "create_app"]

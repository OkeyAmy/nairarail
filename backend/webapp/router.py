"""NairaRail web app router.

Serves the product surface, all same-origin with the API:

* ``GET /`` — product landing page (the API keeps every ``/v1`` route).
* ``GET /app`` and ``GET /app/{path}`` — the SPA shell. Routing is client-side;
  a deep link such as ``/app/send/quote`` renders the same shell.
* ``GET /app/static/app.js`` / ``app.css`` — the no-build-step frontend.
* ``GET /app/config.json`` — non-secret browser config (cluster, RPC, mints,
  desk, caps). It carries no payer, no rate and no key material. The browser
  reads rates from the public ``GET /v1/rate`` and authenticates by signing a
  nonce with the wallet.

Mount with ``install(app)`` rather than ``include_router`` alone: the API
factory already registers a JSON ``GET /`` and Starlette resolves the
first-declared route. ``install`` removes that route, mounts this router, and is
safe to call twice.
"""

from __future__ import annotations

import html
import logging
import mimetypes
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from ..config import Config, load_config

logger = logging.getLogger("nairarail.webapp")

router = APIRouter(tags=["webapp"], include_in_schema=False)

STATIC_DIR = Path(__file__).resolve().parent / "static"
REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_DIST_DIR = REPO_ROOT / "web" / "dist"

ASSET_TYPES = {
    "app.js": "text/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "vault-setup.js": "text/javascript; charset=utf-8",
    "vault-setup.css": "text/css; charset=utf-8",
}

DIST_ALLOWED_PREFIXES = ("assets", "images", "logos", "flags")
DIST_ALLOWED_ROOT_FILES = ("icon.svg", "theme-init.js")

TAB_ROUTES = ("", "send", "activity", "settings")


def _dist_index() -> Path | None:
    candidate = WEB_DIST_DIR / "index.html"
    return candidate if candidate.is_file() else None


def _render_dist_html(*, route: str | None = None, noindex: bool = False) -> str | None:
    index_path = _dist_index()
    if index_path is None:
        return None
    content = index_path.read_text(encoding="utf-8")
    tags: list[str] = []
    if noindex:
        tags.append('<meta name="robots" content="noindex">')
    if route is not None:
        tags.append(f'<meta name="nr-route" content="{html.escape(route, quote=True)}">')
    if tags:
        injection = "\n    ".join(tags) + "\n  </head>"
        content = content.replace("</head>", injection, 1)
    return content


def _safe_dist_file(rel_path: str) -> Path | None:
    base = WEB_DIST_DIR.resolve()
    if not base.is_dir():
        return None
    candidate = (base / rel_path).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


# --------------------------------------------------------------------- helpers
def _config(request: Request) -> Config:
    config = getattr(request.app.state, "config", None)
    if isinstance(config, Config):
        return config
    try:
        return load_config()
    except Exception:  # pragma: no cover - only a broken environment hits this
        return Config()


def _origin(url: str) -> str:
    """Turn a configured RPC URL into a CSP-friendly origin."""

    text = str(url or "").strip()
    if not text.startswith(("http://", "https://")):
        return ""
    parts = text.split("/")
    return "/".join(parts[:3])


def _csp(config: Config) -> str:
    connect = ["'self'", "https://api.devnet.solana.com", "https://*.solana.com"]
    rpc_origin = _origin(config.rpc)
    if rpc_origin and rpc_origin not in connect:
        connect.append(rpc_origin)
    return "; ".join(
        (
            "default-src 'self'",
            "script-src 'self' https://unpkg.com https://cdn.jsdelivr.net",
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
            "img-src 'self' data:",
            f"connect-src {' '.join(connect)}",
            "font-src 'self' https://fonts.gstatic.com",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        )
    )


def _headers(config: Config, *, cache: str = "no-store") -> dict[str, str]:
    return {
        "Cache-Control": cache,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Content-Security-Policy": _csp(config),
    }


def _json_error(status: int, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"ok": False, "code": "NOT_FOUND", "message": message},
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---------------------------------------------------------------------- pages
LANDING_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NairaRail — pay people in naira, from USDC, on Solana</title>
<meta name="description" content="Send USDC, pay naira. The recipient gets cNGN — the Nigerian naira stablecoin — on Solana devnet, with one signature and a receipt they can verify.">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='16' cy='16' r='12' fill='%230c5c3d'/%3E%3C/svg%3E">
<link rel="stylesheet" href="/app/static/app.css">
</head>
<body data-page="landing">
<a class="skip" href="#main">Skip to content</a>
<header class="site-header">
  <a class="brand" href="/">NairaRail</a>
  <nav class="site-nav" aria-label="Site">
    <a href="#product">Product</a>
    <a href="#verify">Receipt</a>
    <a href="/console">Console</a>
    <a class="btn btn-small btn-primary" href="/app">Open app</a>
  </nav>
</header>

<main id="main" class="landing">
  <section class="hero">
    <p class="eyebrow"><span class="dot"></span> Solana devnet · test funds</p>
    <h1>Pay people in naira,<br>from USDC, on Solana.</h1>
    <p class="lede">Send USDC. The recipient gets <strong>cNGN</strong> — the
      Nigerian naira stablecoin, 1 cNGN = ₦1 — in the same atomic transaction,
      at a rate you can see, with one signature, and a receipt they can verify
      without an account.
      <a href="https://www.cngn.co" target="_blank" rel="noopener noreferrer">What is cNGN?</a></p>
    <div class="hero-actions">
      <a class="btn btn-primary btn-wide" href="/app">Start a payout</a>
      <a class="btn btn-ghost" href="#verify">Verify a receipt</a>
    </div>

    <div class="rate-strip" role="status" aria-live="polite" data-rate-strip>
      <div class="rate-strip-top">
        <span class="rate-strip-label">Public rate</span>
        <span class="rate-strip-state" data-rate-state>loading</span>
      </div>
      <strong class="rate-strip-value" data-rate>—</strong>
      <span class="rate-strip-note" data-rate-note>Reading the live quote…</span>
    </div>

    <ul class="claims">
      <li><span aria-hidden="true">◎</span> A rate you can see</li>
      <li><span aria-hidden="true">✎</span> One signature</li>
      <li><span aria-hidden="true">✓</span> A receipt they can verify</li>
    </ul>
  </section>

  <section id="product" class="section">
    <h2 class="section-title">One payout, three moments</h2>
    <div class="grid">
      <article class="card step-card">
        <span class="step-number">01</span>
        <h3>Quote</h3>
        <p>The desk quotes a firm rate, the spread, the amount out and a
          minimum you will accept. The quote expires in seconds and shows a
          countdown.</p>
      </article>
      <article class="card step-card">
        <span class="step-number">02</span>
        <h3>Sign once</h3>
        <p>Your wallet signs one transaction: USDC to the desk, cNGN to the
          recipient, and a receipt memo. The desk co-signs; neither leg can land
          alone.</p>
      </article>
      <article class="card step-card">
        <span class="step-number">03</span>
        <h3>Verify</h3>
        <p>The receipt page recomputes the memo hash and reads both transfers
          from Solana. No account, no screenshot, no trust in this app.</p>
      </article>
    </div>
  </section>

  <section class="section grid grid-2">
    <article class="card">
      <h2>What five dollars looks like</h2>
      <p class="example-line">Send <strong>5.00 USDC</strong> and the reference
        shows <strong data-example-out>—</strong> cNGN after the desk
        spread. The firm quote shows the exact amount you will accept.</p>
      <p class="small muted">The firm quote — rate, spread, fee, minimum out and
        expiry — is shown before you sign. This example is not a promise.</p>
    </article>

    <article id="verify" class="card">
      <h2>Verify a receipt</h2>
      <p class="small muted">Receipt ids start with <code>rc_</code>. Ask the
        payer for the link, or paste the id here.</p>
      <form class="inline-form" data-receipt-lookup novalidate>
        <label class="field">
          <span>Receipt id</span>
          <input name="receipt" inputmode="text" autocomplete="off"
                 spellcheck="false" placeholder="rc_…" required>
        </label>
        <button class="btn btn-secondary" type="submit">Open receipt</button>
        <p class="form-error" data-receipt-error hidden></p>
      </form>
    </article>
  </section>

  <section class="section">
    <div class="trust-strip">
      <div><strong>Devnet only</strong><span>Test funds, no real money.</span></div>
      <div><strong>No custody</strong><span>The desk only co-signs a fill that pays it.</span></div>
      <div><strong>Unknown is not retried</strong><span>A payout with an unclear outcome stops for a human.</span></div>
    </div>
  </section>
</main>

<footer class="site-footer">
  <p><span class="badge badge-dev">devnet · test funds</span> cNGN is the
    Nigerian naira stablecoin issued by
    <a href="https://www.cngn.co" target="_blank" rel="noopener noreferrer">WrappedCBDC Ltd</a>.
    Bank redemption is coming soon and is not part of this build.</p>
  <p class="small">
    <a href="/app">App</a> ·
    <a href="/console">Console</a> ·
    <a href="/docs">API docs</a> ·
    <a href="/health">Health</a> ·
    <a href="/v1/public/metrics">Metrics</a>
  </p>
</footer>

<script src="/app/static/app.js" defer></script>
</body>
</html>
"""

APP_SHELL = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex">
<meta name="nr-route" content="__ROUTE__">
<title>NairaRail — payer app</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='16' cy='16' r='12' fill='%230c5c3d'/%3E%3C/svg%3E">
<link rel="stylesheet" href="/app/static/app.css">
</head>
<body data-page="app">
<a class="skip" href="#view">Skip to content</a>
<header class="app-header">
  <a class="brand" href="/">NairaRail</a>
  <span class="badge badge-dev" title="Solana devnet, test funds only">devnet</span>
  <button class="wallet-pill" type="button" data-wallet-pill
          aria-label="Wallet and network">No wallet</button>
</header>

<main id="view" class="app-main" tabindex="-1">
  <div class="card" aria-busy="true">
    <div class="skeleton skeleton-title"></div>
    <div class="skeleton skeleton-line"></div>
    <div class="skeleton skeleton-line short"></div>
  </div>
  <noscript><p class="card">NairaRail needs JavaScript to connect a wallet and
    read the desk. The API remains available at <code>/v1</code>.</p></noscript>
</main>

<nav class="tabbar" aria-label="Main">
  <a href="#/" data-tab="">Home</a>
  <a href="#/send" data-tab="send">Send</a>
  <a href="#/activity" data-tab="activity">Activity</a>
  <a href="#/settings" data-tab="settings">Settings</a>
</nav>

<div class="toast" data-toast role="status" aria-live="polite" hidden></div>
<script src="/app/static/app.js" defer></script>
</body>
</html>
"""


@router.get("/", response_class=HTMLResponse)
def landing(request: Request) -> HTMLResponse:
    config = _config(request)
    dist_body = _render_dist_html()
    return HTMLResponse(
        dist_body if dist_body is not None else LANDING_HTML,
        status_code=200,
        headers=_headers(config),
    )


@router.get("/guide/{path:path}", response_class=HTMLResponse)
@router.get("/guide", response_class=HTMLResponse)
def guide_shell(request: Request, path: str = "") -> HTMLResponse:
    config = _config(request)
    dist_body = _render_dist_html(route=f"guide/{path}" if path else "guide")
    if dist_body is None:
        return HTMLResponse(LANDING_HTML, status_code=200, headers=_headers(config))
    return HTMLResponse(dist_body, status_code=200, headers=_headers(config))


@router.get("/icon.svg")
@router.get("/theme-init.js")
def dist_root_file(request: Request) -> Response:
    name = request.url.path.lstrip("/")
    if name not in DIST_ALLOWED_ROOT_FILES:
        return _json_error(404, "static asset not found")
    path = _safe_dist_file(name)
    if path is None:
        return _json_error(404, "static asset not found")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media_type,
        headers=_headers(_config(request), cache="public, max-age=3600"),
    )


@router.get("/assets/{asset:path}")
@router.get("/images/{asset:path}")
@router.get("/logos/{asset:path}")
@router.get("/flags/{asset:path}")
def dist_bundle_asset(request: Request, asset: str) -> Response:
    prefix = request.url.path.lstrip("/").split("/", 1)[0]
    if prefix not in DIST_ALLOWED_PREFIXES:
        return _json_error(404, "static asset not found")
    path = _safe_dist_file(f"{prefix}/{asset}")
    if path is None:
        return _json_error(404, "static asset not found")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    cache = "public, max-age=31536000, immutable" if prefix == "assets" else "public, max-age=86400"
    return FileResponse(
        path,
        media_type=media_type,
        headers=_headers(_config(request), cache=cache),
    )


@router.get("/app/config.json")
def app_config(request: Request) -> JSONResponse:
    config = _config(request)
    payload: dict[str, Any] = {
        "ok": True,
        "cluster": config.cluster,
        "rpc": config.rpc,
        "dev_mode": config.dev_mode,
        "usdc_mint": config.usdc_mint,
        "cngn_mint": config.cngn_mint,
        "desk": config.desk_wallet,
        "max_payout_usdc": config.max_payout_usdc,
        "weekly_cap_usdc": config.weekly_cap_usdc,
        "quote_ttl_seconds": config.quote_ttl_seconds,
        "version": config.version,
    }
    # No payer address, no key material, no demo credentials. The browser gets
    # an identity only by signing POST /v1/auth/nonce with a wallet.
    return JSONResponse(payload, headers=_headers(config))


@router.get("/app/static/app.js", response_class=FileResponse)
def app_js(request: Request) -> Response:
    return _asset(request, "app.js")


@router.get("/app/static/app.css", response_class=FileResponse)
def app_css(request: Request) -> Response:
    return _asset(request, "app.css")


@router.get("/app/static/vault-setup.js", response_class=FileResponse)
def vault_setup_js(request: Request) -> Response:
    return _asset(request, "vault-setup.js")


@router.get("/app/static/vault-setup.css", response_class=FileResponse)
def vault_setup_css(request: Request) -> Response:
    return _asset(request, "vault-setup.css")


@router.get("/app/static/{asset:path}")
def missing_asset(asset: str) -> Response:
    # Only the two explicit files above are served. Everything else 404s so a
    # request can never be used to probe the package directory.
    return _json_error(404, "static asset not found")


def _asset(request: Request, name: str) -> Response:
    path = STATIC_DIR / name
    if name not in ASSET_TYPES or not path.is_file():
        return _json_error(404, "static asset not found")
    return FileResponse(
        path,
        media_type=ASSET_TYPES[name],
        headers=_headers(_config(request), cache="no-cache"),
    )


@router.get("/vault-setup", response_class=HTMLResponse)
def vault_setup_page(request: Request) -> Response:
    config = _config(request)
    path = STATIC_DIR / "vault-setup.html"
    if not path.is_file():
        return _json_error(404, "vault setup page not found")
    return FileResponse(
        path,
        media_type="text/html; charset=utf-8",
        headers=_headers(config),
    )


@router.get("/app/{path:path}", response_class=HTMLResponse)
@router.get("/app", response_class=HTMLResponse)
def app_shell(request: Request, path: str = "") -> HTMLResponse:
    config = _config(request)
    dist_body = _render_dist_html(route=path, noindex=True)
    if dist_body is not None:
        return HTMLResponse(dist_body, status_code=200, headers=_headers(config))
    body = APP_SHELL.replace("__ROUTE__", html.escape(path, quote=True))
    return HTMLResponse(body, status_code=200, headers=_headers(config))


# ----------------------------------------------------------------------- mount
def install(app: Any) -> Any:
    """Mount the web app on an existing FastAPI app.

    Removes an earlier ``GET /`` (the API factory adds a JSON root) so this
    landing page is actually reachable. Safe to call more than once.
    """

    if getattr(app.state, "webapp_mounted", False):
        return app
    app.router.routes[:] = [
        route for route in app.router.routes if getattr(route, "path", None) != "/"
    ]
    before = list(app.router.routes)
    app.include_router(router)
    # Put the web app first so it wins even if a caller adds another ``/`` route
    # later. Starlette resolves routes in declaration order.
    added = [route for route in app.router.routes if all(route is not item for item in before)]
    rest = [route for route in app.router.routes if all(route is not item for item in added)]
    app.router.routes[:] = added + rest
    app.state.webapp_mounted = True
    logger.debug("webapp mounted: / and /app")
    return app


__all__ = ["install", "router", "STATIC_DIR", "TAB_ROUTES"]

"""Contract tests for the NairaRail web app (landing, SPA shell, assets).

These tests never run JavaScript. They assert the server contract the browser
depends on: routes, content types, security headers, escaping, and that the
shipped script names the real API endpoints without leaking any key material.
"""

from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.config import Config
from backend.core.auth import b58encode
from backend.webapp import install

# Kept split so the literal legacy header/identifiers do not appear in the
# test tree while the assertions still prove they are absent from the web app.
LEGACY_HEADER = "X-Dev-" + "Payer"
LEGACY_AUTO = "auto" + "_submit"
LEGACY_PAYER = "dev" + "_payer"
LEGACY_LOCAL = "local" + "Storage"
LEGACY_STRINGS = (LEGACY_HEADER, LEGACY_AUTO, LEGACY_PAYER, LEGACY_LOCAL)


def route_paths(routes) -> list[str]:
    """Flatten FastAPI 0.142's nested ``_IncludedRouter`` entries."""

    paths: list[str] = []
    for route in routes:
        path = getattr(route, "path", None)
        if path:
            paths.append(path)
        original = getattr(route, "original_router", None)
        if original is not None:
            paths.extend(route_paths(original.routes))
    return paths


def build_app(config: Config) -> FastAPI:
    """A bare app with an API root, used to prove the landing replaces it."""

    app = FastAPI()

    @app.get("/")
    def api_root() -> dict[str, bool]:
        return {"ok": True}

    app.state.config = config
    install(app)
    return app


# ------------------------------------------------------------------- landing
def test_landing_replaces_the_api_json_root(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert "Pay people in naira" in body
    assert 'href="/app"' in body
    assert "devnet" in body.lower()
    assert "test funds" in body.lower()
    assert '"ok":true' not in body


def test_landing_has_no_hardcoded_rate(client: TestClient) -> None:
    body = client.get("/").text
    # The rate is read from the API in the browser; the HTML must not bake one
    # in. The configured test rate is 1,400 NGN/USD.
    assert "\u20a61,400" not in body
    assert "1,400" not in body


def test_landing_security_headers(client: TestClient) -> None:
    response = client.get("/")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    csp = response.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "https://unpkg.com" in csp
    assert "connect-src 'self'" in csp


# ----------------------------------------------------------------- app shell
def test_app_shell_and_deep_links(client: TestClient) -> None:
    shell = client.get("/app")
    assert shell.status_code == 200
    assert shell.headers["content-type"].startswith("text/html")
    text = shell.text
    if "/assets/" in text:
        # Compiled React frontend (web/dist)
        assert "/theme-init.js" in text
        assert 'id="root"' in text
    else:
        # Fallback vanilla shell when web/dist is absent
        assert "/app/static/app.js" in text
        assert "/app/static/app.css" in text
        assert 'data-tab="send"' in text
        assert 'data-tab="activity"' in text
        assert 'data-tab="settings"' in text
    assert "devnet" in text.lower()

    deep = client.get("/app/send/quote")
    assert deep.status_code == 200
    assert 'name="nr-route" content="send/quote"' in deep.text


def test_shell_escapes_the_reflected_route(client: TestClient) -> None:
    raw = "<script>alert(1)</script>"
    response = client.get("/app/" + quote(raw, safe=""))
    assert response.status_code == 200
    body = response.text
    assert raw not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    # No injected script tags beyond the shell's own static script includes.
    assert body.count("<script") <= 2


def test_shell_is_noindex(client: TestClient) -> None:
    body = client.get("/app").text
    assert 'name="robots" content="noindex"' in body


# --------------------------------------------------------------------- assets
def test_static_assets_are_served(client: TestClient) -> None:
    js = client.get("/app/static/app.js")
    assert js.status_code == 200
    assert js.headers["content-type"].startswith("text/javascript")
    assert "no-cache" in js.headers["cache-control"]
    assert "nosniff" == js.headers["x-content-type-options"]

    css = client.get("/app/static/app.css")
    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert "--green" in css.text


def test_js_names_the_real_api_endpoints(client: TestClient) -> None:
    js = client.get("/app/static/app.js").text
    for endpoint in (
        "/v1/auth/nonce",
        "/v1/auth/verify",
        "/v1/rate",
        "/v1/balances",
        "/v1/payees",
        "/v1/quotes",
        "/v1/payouts",
        "/v1/rules",
        "/v1/config",
        "/app/config.json",
    ):
        assert endpoint in js, endpoint

    # Wallet ownership is proved by a signed message, then a bearer token.
    assert "signMessage" in js
    assert "new TextEncoder()" in js
    assert "base58Encode" in js
    assert "Authorization" in js
    assert 'headers.Authorization = "Bearer " + state.token' in js
    assert 'sessionStorage.setItem("nr.token"' in js
    assert 'sessionStorage.removeItem("nr.token"' in js

    # The old dev shortcuts must be gone from the browser.
    for forbidden in (
        LEGACY_HEADER,
        LEGACY_AUTO,
        LEGACY_PAYER,
        LEGACY_LOCAL,
        "NR_TEST_PAYER_KEYPAIR",
        "NR_DESK_KEYPAIR",
        "/tmp/",
        "secretKey",
        "privateKey",
        "BEGIN PRIVATE",
    ):
        assert forbidden not in js, forbidden

    assert "window.phantom" in js
    assert "solflare" in js
    assert "requireAllSignatures" in js
    assert "No money moved." in js
    assert "WALLET_PARTIAL_SIGN" in js
    assert "Sign out" in js
    assert "unpkg.com/@solana/web3.js@1.99.0" in js

    # Rates come from the public endpoint, never from config and never from a
    # wallet-authenticated desk call.
    assert "/v1/desk/state" not in js
    assert "state.config.rate_micro" not in js
    assert "config.rate_micro" not in js
    assert "RATE_UNAVAILABLE" in js
    assert "rateStatus" in js
    assert "rateError" in js
    assert "\u20a61,400" not in js


def test_rate_is_public_and_never_a_config_fallback() -> None:
    root = Path(__file__).resolve().parents[2] / "webapp"
    js = (root / "static" / "app.js").read_text(encoding="utf-8")
    assert 'api("GET", "/v1/rate"' in js
    assert 'noAuth: true, timeoutMs: 8000' in js
    assert "/v1/desk/state" not in js
    assert "state.config.rate_micro" not in js
    assert "config.rate_micro" not in js
    # Unavailable is a first-class state, not a number.
    assert 'text: "Rate unavailable"' in js
    assert "No rate is shown" in js


def test_rules_form_is_empty_and_posts_user_values() -> None:
    root = Path(__file__).resolve().parents[2] / "webapp"
    js = (root / "static" / "app.js").read_text(encoding="utf-8")
    start = js.index("function ruleForm(")
    end = js.index("async function renderRules(")
    form = js[start:end]

    # Empty inputs: no config caps are baked into the form.
    assert "value:" not in form
    assert "state.config.max_payout_usdc" in form  # only the labelled ceiling text
    assert "Platform maximum" in form
    assert "per_payout_cap_usdc" in form
    assert "weekly_cap_usdc" in form
    assert "min_rate_micro" in form
    assert "approval_threshold_usdc" in form
    assert "payee_allowlist" in form
    assert 'api("POST", "/v1/rules"' in form
    assert "Platform defaults" not in js


def test_rules_required_routes_to_the_form() -> None:
    root = Path(__file__).resolve().parents[2] / "webapp"
    js = (root / "static" / "app.js").read_text(encoding="utf-8")
    assert "function routeToRules(" in js
    snippet = js[js.index("function routeToRules("):]
    snippet = snippet[:260]
    assert "RULES_REQUIRED" in snippet
    assert 'nav("rules")' in snippet
    assert js.count("routeToRules(error)") >= 3


def test_user_defined_rule_is_saved_verbatim(
    api_app: TestClient, signing_key, payer: str
) -> None:
    challenge = api_app.post("/v1/auth/nonce", json={"wallet": payer}).json()
    signature = b58encode(signing_key.sign(challenge["message"].encode("utf-8")).signature)
    token = api_app.post(
        "/v1/auth/verify",
        json={"wallet": payer, "signature": signature, "nonce": challenge["nonce"]},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    expires = int(time.time()) + 3600

    response = api_app.post(
        "/v1/rules",
        json={
            "per_payout_cap_usdc": 2_000_000,
            "weekly_cap_usdc": 8_000_000,
            "min_rate_micro": 1_450_000_000,
            "approval_threshold_usdc": 1_000_000,
            "payee_allowlist": [],
            "expires_at": expires,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    rule = response.json()
    assert rule["per_payout_cap_usdc"] == 2_000_000
    assert rule["weekly_cap_usdc"] == 8_000_000
    assert rule["min_rate_micro"] == 1_450_000_000
    assert rule["approval_threshold_usdc"] == 1_000_000
    assert rule["payee_allowlist"] == []
    assert rule["expires_at"] == expires

    listed = api_app.get("/v1/rules", headers=headers).json()
    assert any(item["id"] == rule["id"] for item in listed)


def test_rule_validation_is_explained(api_app: TestClient, signing_key, payer: str) -> None:
    challenge = api_app.post("/v1/auth/nonce", json={"wallet": payer}).json()
    signature = b58encode(signing_key.sign(challenge["message"].encode("utf-8")).signature)
    token = api_app.post(
        "/v1/auth/verify",
        json={"wallet": payer, "signature": signature, "nonce": challenge["nonce"]},
    ).json()["token"]
    response = api_app.post(
        "/v1/rules",
        json={"per_payout_cap_usdc": 9_000_000, "weekly_cap_usdc": 8_000_000},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 400
    payload = response.json()
    assert payload["code"] == "VALIDATION"
    assert "cannot exceed" in payload["message"]


def test_web_sources_have_no_dev_header_or_server_demo() -> None:
    """A source-level guard, not just the shipped bundle."""

    root = Path(__file__).resolve().parents[2] / "webapp"
    for name in ("router.py", "static/app.js", "static/app.css", "README.md"):
        text = (root / name).read_text(encoding="utf-8")
        for forbidden in LEGACY_STRINGS:
            assert forbidden not in text, f"{forbidden} in {name}"


def test_missing_static_asset_is_404(client: TestClient) -> None:
    response = client.get("/app/static/missing.js")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_static_traversal_cannot_read_python(client: TestClient) -> None:
    response = client.get("/app/static/%2e%2e%2frouter.py")
    assert response.status_code == 404
    assert "def install" not in response.text
    assert "import" not in response.text


# -------------------------------------------------------------------- config
def test_config_has_no_payer_and_no_key_path(
    client: TestClient, config: Config
) -> None:
    response = client.get("/app/config.json")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["cluster"] == "devnet"
    assert payload["dev_mode"] is True
    assert payload["desk"] == config.desk_wallet
    assert "rate_micro" not in payload
    assert "spread_bps" not in payload
    assert LEGACY_PAYER not in payload
    assert "payer" not in payload

    body = response.text
    assert str(config.test_payer_keypair) not in body
    assert "test_payer_keypair" not in body
    assert "secretKey" not in body


def test_config_is_the_same_with_dev_mode_off(tmp_path) -> None:
    config = Config(db=str(tmp_path / "webapp.db"), dev_mode=False)
    with TestClient(build_app(config)) as client:
        payload = client.get("/app/config.json").json()
    assert payload["dev_mode"] is False
    assert LEGACY_PAYER not in payload


# ---------------------------------------------------------------------- auth
def test_public_rate_needs_no_wallet_or_token(api_app: TestClient) -> None:
    response = api_app.get("/v1/rate")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["rate_micro"] == 1_500_000_000
    assert payload["rate_out_micro"] == 1_470_000_000
    assert payload["source"] == "test-feed"
    assert payload["stale"] is False
    assert payload["at"]


def test_the_api_issues_a_bearer_token_for_a_signed_nonce(
    api_app: TestClient, signing_key, payer: str
) -> None:
    challenge = api_app.post("/v1/auth/nonce", json={"wallet": payer})
    assert challenge.status_code == 200, challenge.text
    body = challenge.json()
    assert body["message"].startswith("NairaRail authentication")
    assert body["nonce"]

    signature = b58encode(signing_key.sign(body["message"].encode("utf-8")).signature)
    verified = api_app.post(
        "/v1/auth/verify",
        json={"wallet": payer, "signature": signature, "nonce": body["nonce"]},
    )
    assert verified.status_code == 200, verified.text
    token = verified.json()["token"]
    assert token and verified.json()["payer"] == payer

    authorized = api_app.get(
        "/v1/balances",
        params={"wallet": payer},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert authorized.status_code == 200, authorized.text
    assert authorized.json()["usdc"] == 1_000_000

    anonymous = api_app.get("/v1/balances", params={"wallet": payer})
    assert anonymous.status_code == 401
    assert anonymous.json()["code"] == "AUTH"


def test_unknown_route_is_404(client: TestClient) -> None:
    response = client.get("/definitely-not-a-route")
    assert response.status_code == 404


# -------------------------------------------------------------------- install
def test_install_is_idempotent(config: Config) -> None:
    app = build_app(config)
    before = len(app.router.routes)
    install(app)
    assert len(app.router.routes) == before
    paths = route_paths(app.router.routes)
    assert paths.count("/") == 1
    assert paths.count("/app") == 1


def test_install_keeps_the_real_api_routes(config: Config, tmp_path) -> None:
    api_config = config.with_overrides(db=str(tmp_path / "composed.db"))
    app = create_app(api_config, mount_optional=False)
    install(app)
    with TestClient(app) as client:
        landing = client.get("/")
        assert landing.status_code == 200
        assert landing.headers["content-type"].startswith("text/html")
        assert "Pay people in naira" in landing.text

        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["ok"] is True

        public_config = client.get("/v1/config")
        assert public_config.status_code == 200
        assert public_config.json()["cluster"] == "devnet"

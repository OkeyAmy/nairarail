"""Thin console: a local dev harness, disabled unless explicitly enabled.

This page exists to exercise the dev-mode API (payee -> quote -> auto-submit ->
receipt). It is not a product surface:

- it is served only when ``NR_ALLOW_DEV_AUTH=1``; otherwise ``/console`` is 404;
- the payer is fixed by the server from ``NR_TEST_PAYER``, never typed by the
  visitor, and is sent as ``X-Dev-Payer``;
- every state on the page is labelled as a dev harness with test funds.

No build step, no dependencies. Mount with ``app.include_router(router)``.
"""

from __future__ import annotations

import html
import os
import re

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(tags=["console"])

ALLOW_ENV = "NR_ALLOW_DEV_AUTH"
TEST_PAYER_ENV = "NR_TEST_PAYER"
DEV_MODE_ENV = "NR_DEV_MODE"

# The devnet test payer used by the verify stack. Only a public address.
DEFAULT_TEST_PAYER = "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3"
# Devnet test recipient from evidence/verify-stack.
DEVNET_RECIPIENT = "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv"

_BASE58_WALLET = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
}


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def dev_auth_allowed() -> bool:
    """The console is off unless the operator opts in explicitly."""
    return _truthy(os.environ.get(ALLOW_ENV))


def dev_mode_enabled() -> bool:
    """Mirror the API's dev-mode default (``NR_DEV_MODE=1`` when unset)."""
    value = os.environ.get(DEV_MODE_ENV)
    if value is None:
        return True
    return (value.strip().lower() not in {"0", "false", "no", "off"})


def test_payer() -> str:
    """The one payer this harness may act as. Invalid values fall back safely."""
    candidate = (os.environ.get(TEST_PAYER_ENV) or "").strip()
    if candidate and _BASE58_WALLET.match(candidate):
        return candidate
    return DEFAULT_TEST_PAYER


CONSOLE_DISABLED_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Not found \u2014 NairaRail</title>
<style>
  body {
    font: 14px/1.6 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    margin: 0 auto; max-width: 720px; padding: 48px 20px; color: #111; background: #fff;
  }
  h1 { font-size: 18px; margin: 0 0 8px; }
  p { margin: 0 0 10px; }
  .muted { color: #666; }
  code { background: #f2f2f2; padding: 1px 4px; border-radius: 3px; }
</style>
</head>
<body>
<h1>Not found</h1>
<p><code>/console</code> is a local dev harness, not a product page.</p>
<p class="muted">It is served only when <code>NR_ALLOW_DEV_AUTH=1</code>. This deployment does not enable it.</p>
</body>
</html>
"""


CONSOLE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>NairaRail console (dev harness)</title>
<style>
  body {
    font: 14px/1.55 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    margin: 0 auto; max-width: 880px; padding: 28px 20px 60px;
    color: #111; background: #fff;
  }
  h1 { font-size: 20px; margin: 0 0 4px; }
  h2 { font-size: 14px; margin: 24px 0 8px; text-transform: uppercase; letter-spacing: .06em; }
  .tag {
    font-size: 11px; text-transform: uppercase; letter-spacing: .08em;
    border: 1px solid #a11; color: #a11; border-radius: 3px; padding: 2px 6px;
    vertical-align: middle; margin-left: 6px;
  }
  .banner {
    border: 1px solid #a11; background: #fff2f2; color: #7a0c0c;
    border-radius: 6px; padding: 10px 12px; margin: 14px 0 20px;
  }
  .warn {
    border: 1px solid #b8860b; background: #fff8e1; color: #5c4400;
    border-radius: 6px; padding: 10px 12px; margin: 0 0 20px;
  }
  .muted { color: #666; }
  fieldset { border: 1px solid #ccc; border-radius: 6px; margin: 0 0 14px; padding: 12px 14px; }
  legend { font-weight: 700; padding: 0 5px; }
  label { display: block; margin: 0 0 10px; }
  label input {
    display: block; width: 100%; max-width: 520px; margin-top: 4px;
    padding: 6px 8px; font: inherit; border: 1px solid #999; border-radius: 4px;
  }
  .hint { color: #666; margin: 2px 0 0; font-size: 12px; }
  .actions { display: flex; gap: 10px; margin: 14px 0; }
  button {
    font: inherit; padding: 8px 18px; border: 1px solid #444; border-radius: 4px;
    background: #f2f2f2; cursor: pointer;
  }
  button:disabled { opacity: .5; cursor: default; }
  #btn-pay { background: #111; color: #fff; }
  .status { min-height: 22px; margin: 10px 0; }
  .status.ok { color: #0a6b2e; }
  .status.bad { color: #a11; }
  .status.busy { color: #555; }
  pre {
    background: #f7f7f7; border: 1px solid #ddd; border-radius: 4px;
    padding: 10px; overflow: auto; max-height: 420px; font-size: 12px;
    white-space: pre-wrap; overflow-wrap: anywhere;
  }
  a { color: #0645ad; }
</style>
</head>
<body>
<main id="console" data-test-payer="__TEST_PAYER__">
<h1>NairaRail console <span class="tag">dev harness</span></h1>
<p class="banner">Dev harness \u00b7 devnet only \u00b7 test funds. Not a product surface.
This page is served only when <code>NR_ALLOW_DEV_AUTH=1</code>.</p>
__DEV_MODE_WARNING__

<section>
  <h2>Payer (fixed)</h2>
  <p><code id="payer-label">__TEST_PAYER__</code></p>
  <p class="hint">Set by the server from <code>NR_TEST_PAYER</code> and sent as
  <code>X-Dev-Payer</code>. It cannot be changed from this page and must match the
  test payer keypair used by auto-submit.</p>
</section>

<form id="pay-form" autocomplete="off">
  <fieldset>
    <legend>Payout (test funds)</legend>
    <label>Payee name
      <input id="payee-name" value="Ada" required>
    </label>
    <label>Payee wallet
      <input id="payee-wallet" spellcheck="false" required>
    </label>
    <label>Amount (USDC)
      <input id="amount" value="1" inputmode="decimal" required>
    </label>
    <p class="hint">Recipient is the devnet test wallet from the verify stack. Devnet only; no mainnet.</p>
  </fieldset>

  <div class="actions">
    <button id="btn-pay" type="submit">Pay (test funds)</button>
    <button id="btn-verify" type="button">Verify</button>
  </div>
</form>

<p id="status" class="status" role="status"></p>

<section>
  <h2>Verify a receipt</h2>
  <label>Receipt id
    <input id="receipt-id" spellcheck="false" placeholder="filled after a payout">
  </label>
  <p class="hint">Verify without an id to look up the newest receipt for the fixed payer.</p>
</section>

<section>
  <h2>Links</h2>
  <div id="links" class="muted">No receipt yet.</div>
</section>

<section>
  <h2>Last response (dev harness)</h2>
  <pre id="json">{}</pre>
</section>

<section>
  <h2>HTTP log (dev harness)</h2>
  <pre id="log"></pre>
</section>
</main>

<script>
(function () {
  "use strict";

  var root = document.getElementById("console");
  var PAYER = root ? (root.getAttribute("data-test-payer") || "") : "";
  var DEVNET_RECIPIENT = "__RECIPIENT__";

  function $(id) { return document.getElementById(id); }

  $("payee-wallet").value = DEVNET_RECIPIENT;

  function setStatus(text, kind) {
    var el = $("status");
    el.textContent = "Dev harness \u00b7 test funds \u2014 " + text;
    el.className = "status " + (kind || "");
  }

  function renderJson(payload) {
    $("json").textContent = JSON.stringify(payload, null, 2);
  }

  function logRequest(method, path, status, payload) {
    var line = new Date().toISOString().slice(11, 19) + "  " +
      method + " " + path + "  ->  " + status;
    $("log").textContent = line + "\\n" + $("log").textContent;
    renderJson(payload);
  }

  function api(method, path, body) {
    var headers = { "Accept": "application/json" };
    if (body !== undefined) { headers["Content-Type"] = "application/json"; }
    if (PAYER) { headers["X-Dev-Payer"] = PAYER; }

    return fetch(path, {
      method: method,
      headers: headers,
      body: body === undefined ? undefined : JSON.stringify(body)
    }).then(function (res) {
      return res.text().then(function (text) {
        var data = null;
        try { data = text ? JSON.parse(text) : null; }
        catch (_) { data = { raw: text }; }
        logRequest(method, path, res.status, data);
        if (!res.ok) {
          var message = (data && (data.message || data.detail)) || ("HTTP " + res.status);
          var error = new Error(message);
          error.code = data && data.code;
          error.status = res.status;
          throw error;
        }
        return data;
      });
    }, function (err) {
      logRequest(method, path, "network error", { error: String(err) });
      throw new Error("API unreachable: " + err.message);
    });
  }

  function pickList(data, keys) {
    if (Array.isArray(data)) { return data; }
    if (!data || typeof data !== "object") { return []; }
    for (var i = 0; i < keys.length; i += 1) {
      if (Array.isArray(data[keys[i]])) { return data[keys[i]]; }
    }
    if (Array.isArray(data.data)) { return data.data; }
    if (Array.isArray(data.items)) { return data.items; }
    return [];
  }

  function unwrap(data, key) {
    if (data && typeof data === "object" && data[key]) { return data[key]; }
    return data;
  }

  function toBaseUnits(value) {
    var text = String(value).trim();
    if (!/^\\d+(\\.\\d{1,6})?$/.test(text)) {
      throw new Error("Amount must be a number with up to 6 decimals, e.g. 1.5");
    }
    var parts = text.split(".");
    var whole = parts[0];
    var frac = (parts[1] || "").padEnd(6, "0");
    return (BigInt(whole) * 1000000n + BigInt(frac || "0")).toString();
  }

  function addLink(parent, href, text) {
    var p = document.createElement("p");
    var a = document.createElement("a");
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener";
    a.textContent = text;
    p.appendChild(a);
    parent.appendChild(p);
  }

  function showLinks(receiptId, txid) {
    var box = $("links");
    box.textContent = "";
    box.className = "";
    var found = false;
    if (receiptId) {
      addLink(box, "/r/" + encodeURIComponent(receiptId), "Receipt page  /r/" + receiptId);
      addLink(box, "/v1/receipts/" + encodeURIComponent(receiptId), "Receipt JSON  /v1/receipts/" + receiptId);
      found = true;
    }
    if (txid) {
      addLink(box, "https://explorer.solana.com/tx/" + encodeURIComponent(txid) + "?cluster=devnet",
        "Explorer  " + txid.slice(0, 12) + "...");
      found = true;
    }
    if (!found) {
      box.className = "muted";
      box.textContent = "No receipt yet.";
    }
  }

  function receiptIdFrom(data) {
    if (!data) { return null; }
    var receipt = data.receipt || (data.payout && data.payout.receipt);
    if (receipt && receipt.id) { return receipt.id; }
    if (data.receipt_id) { return data.receipt_id; }
    if (data.payout && data.payout.receipt_id) { return data.payout.receipt_id; }
    return null;
  }

  function ensurePayee(name, wallet) {
    return api("GET", "/v1/payees").then(function (data) {
      var payees = pickList(data, ["payees"]);
      for (var i = 0; i < payees.length; i += 1) {
        if (String(payees[i].wallet || "").toLowerCase() === wallet.toLowerCase()) {
          return payees[i];
        }
      }
      return api("POST", "/v1/payees", { name: name, wallet: wallet }).then(function (created) {
        return unwrap(created, "payee");
      });
    });
  }

  function pay(event) {
    event.preventDefault();
    var button = $("btn-pay");
    button.disabled = true;
    setStatus("Paying\u2026", "busy");

    var name = $("payee-name").value.trim();
    var wallet = $("payee-wallet").value.trim();
    var amount;

    Promise.resolve().then(function () {
      if (!PAYER) { throw new Error("No test payer configured on the server"); }
      if (!name) { throw new Error("Payee name is required"); }
      if (!wallet) { throw new Error("Payee wallet is required"); }
      amount = toBaseUnits($("amount").value);
      return ensurePayee(name, wallet);
    }).then(function (payee) {
      if (!payee || !payee.id) { throw new Error("Payee was not created: no id returned"); }
      return api("POST", "/v1/quotes", {
        payee_id: payee.id,
        amount_in_usdc: amount
      }).then(function (data) { return unwrap(data, "quote"); });
    }).then(function (quote) {
      if (!quote || !quote.id) { throw new Error("Quote was not returned: no id"); }
      return api("POST", "/v1/payouts", {
        quote_id: quote.id,
        auto_submit: true
      });
    }).then(function (result) {
      var payout = unwrap(result, "payout") || {};
      var receiptId = receiptIdFrom(result);
      var receipt = unwrap(result, "receipt") || {};
      if (receiptId) { $("receipt-id").value = receiptId; }
      showLinks(receiptId, payout.txid || receipt.txid);
      setStatus(
        "Payout " + (payout.status || "submitted") + "." +
        (receiptId ? " Receipt ready." : " No receipt in the response yet."),
        "ok"
      );
    }).catch(function (err) {
      setStatus((err && err.message) || String(err), "bad");
    }).then(function () {
      button.disabled = false;
    });
  }

  function verify() {
    var button = $("btn-verify");
    button.disabled = true;
    setStatus("Verifying\u2026", "busy");
    var id = $("receipt-id").value.trim();

    Promise.resolve().then(function () {
      if (id) { return id; }
      return api("GET", "/v1/payouts?payer=" + encodeURIComponent(PAYER)).then(function (data) {
        var payouts = pickList(data, ["payouts"]);
        var withReceipt = payouts.filter(function (p) {
          return p && (p.receipt_id || (p.receipt && p.receipt.id));
        });
        if (!withReceipt.length) {
          throw new Error("No payouts with receipts for this payer yet");
        }
        withReceipt.sort(function (a, b) {
          return String(b.created_at || "").localeCompare(String(a.created_at || ""));
        });
        var newest = withReceipt[0];
        return newest.receipt_id || (newest.receipt && newest.receipt.id);
      });
    }).then(function (receiptId) {
      $("receipt-id").value = receiptId;
      return api("GET", "/v1/receipts/" + encodeURIComponent(receiptId)).then(function (data) {
        return { id: receiptId, receipt: unwrap(data, "receipt") || {} };
      });
    }).then(function (result) {
      showLinks(result.id, result.receipt.txid);
      setStatus("Receipt loaded. Open the receipt page to verify it against the chain.", "ok");
    }).catch(function (err) {
      setStatus((err && err.message) || String(err), "bad");
    }).then(function () {
      button.disabled = false;
    });
  }

  $("pay-form").addEventListener("submit", pay);
  $("btn-verify").addEventListener("click", verify);
})();
</script>
</body>
</html>
"""

DEV_MODE_WARNING = (
    '<p class="warn"><code>NR_DEV_MODE</code> is off, so the API will reject '
    "<code>X-Dev-Payer</code> until dev mode is enabled.</p>"
)


def render_console() -> str:
    payer = html.escape(test_payer(), quote=True)
    warning = "" if dev_mode_enabled() else DEV_MODE_WARNING
    return (
        CONSOLE_HTML.replace("__TEST_PAYER__", payer)
        .replace("__RECIPIENT__", html.escape(DEVNET_RECIPIENT, quote=True))
        .replace("__DEV_MODE_WARNING__", warning)
    )


@router.get("/console", response_class=HTMLResponse)
def console() -> HTMLResponse:
    if not dev_auth_allowed():
        return HTMLResponse(CONSOLE_DISABLED_HTML, status_code=404, headers=HEADERS)
    return HTMLResponse(render_console(), status_code=200, headers=HEADERS)


@router.get("/console/", response_class=HTMLResponse, include_in_schema=False)
def console_slash() -> HTMLResponse:
    return console()

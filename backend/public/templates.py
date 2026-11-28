"""HTML templates for the public receipt page.

Server-rendered with Jinja2, one inline stylesheet, no external assets, no
build step. Every value from the store is autoescaped.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

from jinja2 import DictLoader, Environment, select_autoescape

from . import store
from .format import (
    NGN,
    derive_rate_micro,
    format_base_units,
    format_percent_from_bps,
    format_rate,
    to_int,
)

BASE_CSS = """
:root {
  color-scheme: dark light;
  --bg: #0a0c10;
  --surface: #12151b;
  --surface-2: #171b23;
  --line: #262c37;
  --text: #e9ecf2;
  --muted: #9aa3b2;
  --accent: #7cc4ff;
  --ok: #3ecf8e;
  --bad: #ff6b6b;
  --warn: #ffc857;
  --neutral: #8b93a3;
  --radius: 14px;
}
@media (prefers-color-scheme: light) {
  :root {
    --bg: #f4f6f9;
    --surface: #ffffff;
    --surface-2: #f0f3f7;
    --line: #dde3ec;
    --text: #12161d;
    --muted: #5b6573;
    --accent: #0b6bcb;
  }
}
* { box-sizing: border-box; }
html, body { margin: 0; }
body {
  background: var(--bg);
  color: var(--text);
  font: 16px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
        Helvetica, Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
}
main { max-width: 720px; margin: 0 auto; padding: 18px 16px 56px; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
code, .mono, .hash {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.top {
  display: flex; align-items: center; justify-content: space-between;
  gap: 12px; flex-wrap: wrap; margin-bottom: 18px;
}
.brand { font-weight: 650; letter-spacing: -0.01em; }
.badge {
  display: inline-block; padding: 3px 9px; border-radius: 999px;
  font-size: 12px; font-weight: 600; border: 1px solid var(--line);
  color: var(--muted); background: var(--surface-2); vertical-align: middle;
}
.badge.devnet { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 40%, transparent); }
.pill {
  display: inline-flex; align-items: center; gap: 7px;
  padding: 6px 12px; border-radius: 999px; font-size: 13px; font-weight: 650;
  border: 1px solid var(--line); background: var(--surface-2);
}
.pill::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--neutral); }
.state-verified { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 45%, transparent); }
.state-verified::before { background: var(--ok); }
.state-mismatch { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 45%, transparent); }
.state-mismatch::before { background: var(--bad); }
.state-not-found { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 45%, transparent); }
.state-not-found::before { background: var(--warn); }
.state-unavailable { color: var(--neutral); }
.state-unavailable::before { background: var(--neutral); }
.card {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: 18px;
  margin: 0 0 14px;
}
.hero { padding: 22px 18px; }
.eyebrow {
  margin: 0 0 4px; font-size: 12px; letter-spacing: 0.09em;
  text-transform: uppercase; color: var(--muted); font-weight: 650;
}
.hero-amount {
  margin: 0; font-size: clamp(30px, 8vw, 44px); line-height: 1.1;
  letter-spacing: -0.03em; font-variant-numeric: tabular-nums;
}
.hero-amount .unit { font-size: 0.45em; color: var(--muted); font-weight: 550; margin-left: 4px; }
.hero-sub { margin: 8px 0 0; color: var(--muted); font-size: 15px; }
.hero-sub strong { color: var(--text); font-weight: 600; }
h2 {
  margin: 0 0 12px; font-size: 13px; letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--muted); font-weight: 650;
}
.rows { margin: 0; }
.row {
  display: grid; grid-template-columns: 130px 1fr; gap: 4px 12px;
  padding: 8px 0; border-bottom: 1px solid var(--line);
}
.row:last-child { border-bottom: 0; }
.row dt { color: var(--muted); font-size: 14px; }
.row dd { margin: 0; font-size: 14px; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.row dd.num { text-align: right; }
@media (max-width: 460px) {
  .row { grid-template-columns: 1fr; gap: 1px; padding: 8px 0; }
  .row dd.num { text-align: left; }
}
.leg {
  background: var(--surface-2); border: 1px solid var(--line);
  border-radius: 10px; padding: 12px; margin: 0 0 10px;
}
.leg:last-child { margin-bottom: 0; }
.leg-top { display: flex; justify-content: space-between; gap: 10px; align-items: baseline; }
.leg-asset { font-weight: 650; }
.leg-amt { font-variant-numeric: tabular-nums; font-weight: 650; }
.leg-meta { color: var(--muted); font-size: 12.5px; overflow-wrap: anywhere; margin-top: 4px; }
.hash {
  display: block; font-size: 12px; line-height: 1.5; overflow-wrap: anywhere;
  background: var(--surface-2); border: 1px solid var(--line);
  border-radius: 8px; padding: 8px 10px; margin-top: 4px;
}
.hash.ok { border-color: color-mix(in srgb, var(--ok) 45%, transparent); }
.hash.bad { border-color: color-mix(in srgb, var(--bad) 45%, transparent); }
.hash.missing { color: var(--muted); }
.hash-label { font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; }
.note { color: var(--muted); font-size: 13.5px; margin: 10px 0 0; }
.note.bad { color: var(--bad); }
.note.ok { color: var(--ok); }
details { margin-top: 12px; }
summary { cursor: pointer; color: var(--muted); font-size: 13.5px; }
pre {
  margin: 8px 0 0; padding: 10px; border-radius: 8px; background: var(--surface-2);
  border: 1px solid var(--line); font-size: 12px; line-height: 1.55;
  white-space: pre-wrap; overflow-wrap: anywhere;
}
button {
  appearance: none; border: 1px solid var(--line); background: var(--surface-2);
  color: var(--text); border-radius: 9px; padding: 9px 13px; font: inherit;
  font-size: 13.5px; cursor: pointer; margin-top: 12px;
}
button:hover { border-color: var(--accent); }
.links { display: flex; gap: 14px; flex-wrap: wrap; margin-top: 10px; }
.foot { color: var(--muted); font-size: 12.5px; line-height: 1.6; margin-top: 26px; }
.foot p { margin: 0 0 7px; }
.empty-id { overflow-wrap: anywhere; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
"""

TEMPLATES = {
    "base.html": """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{% block title %}Receipt{% endblock %} \u2014 NairaRail</title>
<style>{{ css }}</style>
</head>
<body data-memo-hash="{{ memo_hash or '' }}">
<main>
{% block content %}{% endblock %}
<footer class="foot">
<p>NairaRail \u00b7 devnet build \u00b7 test funds only. No mainnet transaction is shown here.</p>
<p>cNGN is an issuer test token. The issuer holds freeze authority and a permanent delegate; it can freeze transfers. That is a deliberate issuer control, not a bug in this receipt.</p>
<p>This page verifies from the chain and the memo. It does not ask you to trust a server flag.</p>
</footer>
</main>
{% block scripts %}{% endblock %}
</body>
</html>
""",
    "receipt.html": """{% extends "base.html" %}
{% block title %}{{ state_label }} \u00b7 Receipt {{ receipt_id_short }}{% endblock %}
{% block content %}
<div class="top">
  <div class="brand">NairaRail <span class="badge devnet">{{ network_label }} \u00b7 test funds</span></div>
  <span class="pill state-{{ state }}" data-state="{{ state }}">{{ state_label }}</span>
</div>

<section class="card hero">
  <p class="eyebrow">Paid to recipient</p>
  <p class="hero-amount">{{ amount_out }}<span class="unit">cNGN</span></p>
  <p class="hero-sub">
    from <strong>{{ amount_in }} USDC</strong>
    {% if rate %}at <strong>{{ rate_symbol }}{{ rate }}</strong> per USDC{% endif %}
    {% if payee_name %} \u00b7 {{ payee_name }}{% endif %}
  </p>
  {% if payout_status %}<p class="note">Payout status: <strong>{{ payout_status }}</strong></p>{% endif %}
</section>

<section class="card">
  <h2>Verification</h2>
  <p class="note {{ 'ok' if state == 'verified' else ('bad' if state == 'mismatch' else '') }}">{{ state_detail }}</p>

  <div style="margin-top:14px">
    <span class="hash-label">Stored memo hash</span>
    <code class="hash {{ stored_class }}">{{ stored_hash or 'not stored' }}</code>
    <span class="hash-label" style="display:block;margin-top:10px">Recomputed in Python (SHA-256 of memo)</span>
    <code class="hash {{ computed_class }}">{{ computed_hash or 'no memo to hash' }}</code>
    <span class="hash-label" style="display:block;margin-top:10px">Memo hash on chain</span>
    <code class="hash {{ chain_class }}">{{ chain_hash or 'not returned by chain' }}</code>
  </div>

  {% if state == 'unavailable' %}
  <p class="note">The chain verifier at <span class="mono">{{ chain_url }}</span> could not be reached. The amounts and memo below are from the store; they are not chain-verified right now.</p>
  {% endif %}

  {% if memo_text %}
  <details>
    <summary>Memo (the exact string that is hashed)</summary>
    <pre id="memo-text">{{ memo_text }}</pre>
  </details>
  <button id="recompute" type="button">Recompute hash in this browser</button>
  <p id="recompute-out" class="note"></p>
  {% else %}
  <p class="note">No memo is stored with this receipt.</p>
  {% endif %}
</section>

<section class="card">
  <h2>Transfer</h2>
  <dl class="rows">
    <div class="row"><dt>Payer</dt><dd class="mono">{{ payer_short }}</dd></div>
    <div class="row"><dt>Recipient</dt><dd class="mono">{{ recipient_short }}</dd></div>
    <div class="row"><dt>Amount in</dt><dd class="num">{{ amount_in }} USDC</dd></div>
    <div class="row"><dt>Amount out</dt><dd class="num">{{ amount_out }} cNGN</dd></div>
    {% if rate %}<div class="row"><dt>Rate</dt><dd class="num">{{ rate_symbol }}{{ rate }} / USDC</dd></div>{% endif %}
    {% if fee %}<div class="row"><dt>Fee</dt><dd class="num">{{ fee }} USDC</dd></div>{% endif %}
    {% if spread %}<div class="row"><dt>Spread</dt><dd class="num">{{ spread }}</dd></div>{% endif %}
    {% if min_out %}<div class="row"><dt>Minimum out</dt><dd class="num">{{ min_out }} cNGN</dd></div>{% endif %}
    <div class="row"><dt>Transaction</dt><dd class="mono">{% if txid %}<a href="{{ explorer_url }}" rel="noopener">{{ txid_short }}</a>{% else %}\u2014{% endif %}</dd></div>
    <div class="row"><dt>Slot</dt><dd class="num">{{ slot_display }}</dd></div>
    <div class="row"><dt>Time</dt><dd>{{ created_at_display }}</dd></div>
    <div class="row"><dt>Receipt id</dt><dd class="mono">{{ receipt_id }}</dd></div>
  </dl>
  {% if payer or recipient %}
  <details>
    <summary>Full addresses</summary>
    <pre>payer:     {{ payer or '\u2014' }}
recipient: {{ recipient or '\u2014' }}{% if desk %}
desk:      {{ desk }}{% endif %}{% if txid %}
txid:      {{ txid }}{% endif %}</pre>
  </details>
  {% endif %}
</section>

<section class="card">
  <h2>Both legs, one transaction</h2>
  {% if legs %}
    {% for leg in legs %}
    <div class="leg">
      <div class="leg-top">
        <span class="leg-asset">Leg {{ leg.index }} \u00b7 {{ leg.symbol }}</span>
        <span class="leg-amt">{{ leg.amount }}</span>
      </div>
      <div class="leg-meta mono">mint {{ leg.mint }}</div>
      <div class="leg-meta mono">from {{ leg.source_short }} \u2192 {{ leg.destination_short }}</div>
    </div>
    {% endfor %}
  {% else %}
    <p class="note">No transfer legs are stored for this receipt. Check the transaction on the explorer.</p>
  {% endif %}
</section>
{% endblock %}
{% block scripts %}
<script>
(function () {
  var btn = document.getElementById('recompute');
  if (!btn) return;
  var out = document.getElementById('recompute-out');
  var memoEl = document.getElementById('memo-text');
  var stored = document.body.getAttribute('data-memo-hash') || '';
  btn.addEventListener('click', function () {
    if (!window.crypto || !window.crypto.subtle || !memoEl) {
      out.textContent = 'This browser cannot compute SHA-256. Compare the hashes above instead.';
      out.className = 'note';
      return;
    }
    var bytes = new TextEncoder().encode(memoEl.textContent);
    window.crypto.subtle.digest('SHA-256', bytes).then(function (buffer) {
      var hex = Array.prototype.map.call(new Uint8Array(buffer), function (b) {
        return b.toString(16).padStart(2, '0');
      }).join('');
      if (stored && hex === stored) {
        out.textContent = 'Browser hash matches the stored hash: ' + hex;
        out.className = 'note ok';
      } else {
        out.textContent = 'Browser hash ' + hex + ' does not match the stored hash' + (stored ? ' ' + stored : '') + '.';
        out.className = 'note bad';
      }
    }).catch(function () {
      out.textContent = 'Browser hashing failed. Compare the hashes above instead.';
      out.className = 'note';
    });
  });
})();
</script>
{% endblock %}
""",
    "not_found.html": """{% extends "base.html" %}
{% block title %}Receipt not found{% endblock %}
{% block content %}
<div class="top">
  <div class="brand">NairaRail <span class="badge devnet">{{ network_label }} \u00b7 test funds</span></div>
  <span class="pill state-not-found" data-state="not-found">Not found</span>
</div>
<section class="card hero">
  <p class="eyebrow">Receipt</p>
  <p class="hero-amount">No receipt<span class="unit">with this id</span></p>
  <p class="hero-sub">Nothing in the receipt store matches <span class="empty-id">{{ receipt_id }}</span>.</p>
</section>
<section class="card">
  <h2>What this means</h2>
  <p class="note">No money movement is shown. If you were sent this link, ask the payer for the receipt link from their payout, or check the transaction id on a Solana explorer.</p>
</section>
{% endblock %}
""",
    "unavailable.html": """{% extends "base.html" %}
{% block title %}Receipt store unavailable{% endblock %}
{% block content %}
<div class="top">
  <div class="brand">NairaRail <span class="badge devnet">{{ network_label }} \u00b7 test funds</span></div>
  <span class="pill state-unavailable" data-state="unavailable">Unavailable</span>
</div>
<section class="card hero">
  <p class="eyebrow">Receipt</p>
  <p class="hero-amount">Cannot read<span class="unit">the receipt store</span></p>
  <p class="hero-sub">{{ detail }}</p>
</section>
<section class="card">
  <h2>What this means</h2>
  <p class="note">This is not a verification result. The page will work again once the database is reachable.</p>
</section>
{% endblock %}
""",
}

_env = Environment(
    loader=DictLoader(TEMPLATES),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _short(value: Any, head: int = 6, tail: int = 4) -> str:
    if value is None or value == "":
        return "\u2014"
    text = str(value)
    if len(text) <= head + tail + 1:
        return text
    return f"{text[:head]}\u2026{text[-tail:]}"


def _money(value: Any, decimals: int = 6) -> str:
    text = format_base_units(value, decimals, group=True)
    if text == "\u2014":
        return text
    if "." not in text:
        return f"{text}.00"
    whole, frac = text.split(".", 1)
    if len(frac) == 1:
        return f"{whole}.{frac}0"
    return text


def _mint_label(mint: Any, decimals: Any = None) -> tuple[str, int]:
    usdc = os.environ.get("NR_USDC_MINT", store.USDC_MINT)
    cngn = os.environ.get("NR_CNGN_MINT", store.CNGN_MINT)
    try:
        decimals_int = int(decimals) if decimals is not None else 6
    except (TypeError, ValueError):
        decimals_int = 6
    if mint == cngn:
        return "cNGN", 6
    if mint == usdc:
        return "USDC", 6
    return "SPL token", decimals_int


def _display_time(value: Any) -> str:
    if not value:
        return "\u2014"
    text = str(value).strip()
    if not text:
        return "\u2014"
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        parsed = parsed.astimezone(timezone.utc)
        return parsed.strftime("%d %b %Y, %H:%M UTC")
    except ValueError:
        return text


def _network_label() -> str:
    cluster = os.environ.get("NR_CLUSTER", "devnet")
    return "Mainnet" if cluster == "mainnet-beta" else cluster.capitalize()


def _explorer_url(txid: str | None) -> str:
    if not txid:
        return ""
    cluster = os.environ.get("NR_CLUSTER", "devnet")
    suffix = "" if cluster == "mainnet-beta" else f"?cluster={cluster}"
    return f"https://explorer.solana.com/tx/{txid}{suffix}"


def _hash_class(value: str | None, computed: str | None, required: bool = False) -> str:
    if not value:
        return "missing"
    if computed and value == computed:
        return "ok"
    if computed:
        return "bad"
    return "missing" if required else ""


def _leg_rows(view: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for index, leg in enumerate(view.get("legs") or [], start=1):
        symbol, decimals = _mint_label(leg.get("mint"), leg.get("decimals"))
        rows.append(
            {
                "index": index,
                "symbol": symbol,
                "amount": _money(leg.get("amount"), decimals),
                "mint": leg.get("mint"),
                "mint_short": _short(leg.get("mint"), 6, 6),
                "source_short": _short(leg.get("source"), 6, 4),
                "destination_short": _short(leg.get("destination"), 6, 4),
            }
        )
    return rows


def receipt_context(
    view: dict[str, Any], verification: dict[str, Any]
) -> dict[str, Any]:
    rate = format_rate(view.get("rate_value")) if view.get("rate_value") is not None else None
    if rate is None:
        derived = derive_rate_micro(view.get("amount_in_usdc"), view.get("amount_out_cngn"))
        if derived is not None:
            rate = format_rate(derived)

    computed_hash = verification.get("computed_hash")
    stored_hash = verification.get("stored_hash")
    chain_hash = verification.get("chain_hash") or verification.get("chain_computed_hash")

    state = verification.get("state", "unavailable")
    state_labels = {
        "verified": "Verified",
        "mismatch": "Mismatch",
        "not-found": "Not found",
        "unavailable": "Verification unavailable",
    }

    receipt_id = str(view.get("id") or "")
    txid = view.get("txid")
    memo_text = verification.get("memo_text")
    if memo_text is None:
        memo_text = None

    return {
        "css": BASE_CSS,
        "network_label": _network_label(),
        "state": state,
        "state_label": state_labels.get(state, "Unknown"),
        "state_detail": verification.get("detail") or "",
        "memo_hash": stored_hash or computed_hash or "",
        "memo_text": memo_text,
        "stored_hash": stored_hash,
        "computed_hash": computed_hash,
        "chain_hash": chain_hash,
        "stored_class": _hash_class(stored_hash, computed_hash),
        "computed_class": "ok" if computed_hash else "missing",
        "chain_class": _hash_class(chain_hash, computed_hash, required=True),
        "receipt_id": receipt_id,
        "receipt_id_short": _short(receipt_id, 8, 4),
        "txid": txid,
        "txid_short": _short(txid, 8, 8) if txid else "\u2014",
        "explorer_url": _explorer_url(str(txid)) if txid else "",
        "slot_display": (
            str(to_int(view.get("slot"))) if to_int(view.get("slot")) is not None else "\u2014"
        ),
        "created_at_display": _display_time(view.get("created_at")),
        "payer": view.get("payer"),
        "payer_short": _short(view.get("payer"), 6, 4),
        "recipient": view.get("recipient"),
        "recipient_short": _short(view.get("recipient"), 6, 4),
        "payee_name": view.get("payee_name"),
        "amount_in": _money(view.get("amount_in_usdc")),
        "amount_out": _money(view.get("amount_out_cngn")),
        "rate": rate,
        "rate_symbol": NGN,
        "fee": _money(view.get("fee_usdc")) if view.get("fee_usdc") is not None else None,
        "spread": format_percent_from_bps(view.get("spread_bps")),
        "min_out": (
            _money(view.get("min_out_cngn"))
            if view.get("min_out_cngn") is not None
            else None
        ),
        "payout_status": view.get("payout_status"),
        "desk": view.get("desk"),
        "legs": _leg_rows(view),
    }


def render_receipt(view: dict[str, Any], verification: dict[str, Any]) -> str:
    return _env.get_template("receipt.html").render(**receipt_context(view, verification))


def render_not_found(receipt_id: str) -> str:
    return _env.get_template("not_found.html").render(
        css=BASE_CSS,
        network_label=_network_label(),
        receipt_id=str(receipt_id),
        memo_hash="",
    )


def render_store_unavailable(detail: str) -> str:
    return _env.get_template("unavailable.html").render(
        css=BASE_CSS,
        network_label=_network_label(),
        detail=detail,
        memo_hash="",
    )

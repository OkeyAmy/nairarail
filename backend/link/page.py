"""Server-side rendering for ``GET /link``.

The page is one static file (``backend/web/link.html``) with three JSON
placeholders. No framework, no build step. Values are injected with
``json.dumps`` and ``<`` escaped so a pasted code or URL cannot break out of the
inline script.
"""

from __future__ import annotations

import html
import json
from functools import lru_cache
from pathlib import Path

_TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "web" / "link.html"

_FALLBACK = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NairaRail — link unavailable</title>
<body style="font-family:system-ui,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem">
<h1>Link page unavailable</h1>
<p>The link page asset is missing on this server. Ask the bot for a new link.</p>
</body></html>
"""


def _script_json(value: object) -> str:
    return (
        json.dumps(value)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


@lru_cache(maxsize=1)
def _template() -> str:
    try:
        return _TEMPLATE_PATH.read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - packaging accident
        return _FALLBACK


def render_link_page(*, code: str, api_base: str, bot_username: str = "") -> str:
    return (
        _template()
        .replace("__API_BASE_JSON__", _script_json(api_base))
        .replace("__CODE_JSON__", _script_json(code))
        .replace("__BOT_USERNAME_JSON__", _script_json(bot_username))
    )


def render_error_page(*, title: str, message: str, bot_username: str = "") -> str:
    """A small standalone page for a missing or malformed code."""

    return_to = ""
    if bot_username:
        url = "https://t.me/" + html.escape(bot_username, quote=True)
        return_to = (
            f'<p><a class="button" href="{url}">Return to Telegram</a></p>'
        )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="dark light">
<title>NairaRail — {html.escape(title)}</title>
<style>
:root {{ color-scheme: dark light; }}
body {{
  margin: 0; min-height: 100vh; display: grid; place-items: center;
  background: Canvas; color: CanvasText;
  font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
}}
main {{ width: min(32rem, 100%); padding: 2rem 1.25rem; }}
h1 {{ font-size: 1.5rem; margin: 0 0 .5rem; }}
p {{ margin: 0 0 1rem; color: color-mix(in srgb, CanvasText 72%, Canvas); }}
.button {{
  display: inline-block; padding: .85rem 1.1rem; border-radius: .75rem;
  background: #14f195; color: #08130d; font-weight: 650; text-decoration: none;
}}
</style>
</head>
<body><main>
<p style="font-weight:700;letter-spacing:.02em">NairaRail</p>
<h1>{html.escape(title)}</h1>
<p>{html.escape(message)}</p>
{return_to}
</main></body></html>
"""


__all__ = ["render_error_page", "render_link_page"]

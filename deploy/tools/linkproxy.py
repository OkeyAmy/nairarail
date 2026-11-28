#!/usr/bin/env python3
"""Link-only reverse proxy for the HTTPS tunnel.

The full API must not be exposed publicly just so a phone can sign a wallet
link. This proxy forwards only:

    GET  /link
    GET  /v1/link/status
    POST /v1/link/verify
    POST /v1/link/code      (bot-only; harmless, still token-gated)

Everything else returns 404. Run on 127.0.0.1:8792 and tunnel that port.
"""
from __future__ import annotations

import http.server
import urllib.error
import urllib.request

UPSTREAM = "http://127.0.0.1:8790"
ALLOWED = {
    ("GET", "/link"),
    ("GET", "/v1/link/status"),
    ("POST", "/v1/link/verify"),
    ("POST", "/v1/link/code"),
    ("GET", "/health"),
}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "NairaRailLinkProxy/1.0"

    def _allowed(self) -> bool:
        path = self.path.split("?", 1)[0]
        return (self.command, path) in ALLOWED

    def _proxy(self) -> None:
        if not self._allowed():
            body = b'{"ok":false,"code":"NOT_FOUND","message":"not exposed"}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        length = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(length) if length else None
        req = urllib.request.Request(
            UPSTREAM + self.path,
            data=data,
            method=self.command,
            headers={
                k: v
                for k, v in self.headers.items()
                if k.lower() in {"content-type", "accept", "x-bot-token"}
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = resp.read()
                self.send_response(resp.status)
                for key in ("Content-Type", "Content-Security-Policy", "Cache-Control"):
                    value = resp.headers.get(key)
                    if value:
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            self.send_response(exc.code)
            self.send_header("Content-Type", exc.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except Exception:
            body = b'{"ok":false,"code":"UNAVAILABLE","message":"link service unavailable"}'
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    do_GET = _proxy
    do_POST = _proxy

    def log_message(self, fmt: str, *args) -> None:  # quiet
        return


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("127.0.0.1", 8792), Handler).serve_forever()

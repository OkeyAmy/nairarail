"""Minimal Telegram Bot API client.

Only the five methods the bot needs. The transport is a plain callable, so tests
inject a fake and the HTTP path stays small enough to read:

    transport(method: str, payload: dict) -> dict  # full Bot API envelope

No framework, no polling here. ``TelegramBot`` owns the loop.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence


class TelegramError(RuntimeError):
    """The Bot API returned ``ok: false`` (or the transport was unusable)."""

    def __init__(
        self,
        description: str,
        *,
        code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(description)
        self.description = description
        self.code = code
        self.retry_after = retry_after

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return (
            f"TelegramError(code={self.code!r}, retry_after={self.retry_after!r}, "
            f"description={self.description!r})"
        )


class Transport(Protocol):
    """A callable that performs one Bot API method and returns the envelope."""

    def __call__(self, method: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        ...


class HttpTransport:
    """``httpx`` transport for ``https://api.telegram.org/bot<token>/<method>``."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = "https://api.telegram.org",
        timeout: float = 40.0,
        http_client: Any | None = None,
    ) -> None:
        if not token:
            raise ValueError("bot token is required for the HTTP transport")
        self._token = token
        self._base_url = base_url.rstrip("/")
        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            import httpx

            self._client = httpx.Client(timeout=timeout)
            self._owns_client = True

    @property
    def _url_base(self) -> str:
        return f"{self._base_url}/bot{self._token}"

    def __call__(self, method: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        import httpx

        url = f"{self._url_base}/{method}"
        try:
            response = self._client.post(url, json=dict(payload))
        except httpx.HTTPError as exc:
            # Never interpolate the exception: its text can include the request
            # URL, and the URL contains the bot token.
            raise TelegramError(
                "Telegram transport failed "
                f"({type(exc).__name__}); the bot token is not shown"
            ) from None
        try:
            data = response.json()
        except ValueError as exc:
            raise TelegramError(
                f"Telegram returned non-JSON (HTTP {response.status_code})"
            ) from exc
        if not isinstance(data, Mapping):
            raise TelegramError("Telegram returned an unexpected payload")
        return data

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "HttpTransport":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class BotClient:
    """Typed wrapper around the handful of Bot API methods we use."""

    def __init__(
        self,
        token: str,
        *,
        transport: Transport | None = None,
        base_url: str = "https://api.telegram.org",
        timeout: float = 40.0,
        http_client: Any | None = None,
    ) -> None:
        self._transport: Transport
        if transport is not None:
            self._transport = transport
        else:
            self._transport = HttpTransport(
                token,
                base_url=base_url,
                timeout=timeout,
                http_client=http_client,
            )

    # ------------------------------------------------------------------ core
    def call(self, method: str, payload: Mapping[str, Any] | None = None) -> Any:
        envelope = self._transport(method, dict(payload or {}))
        if not envelope.get("ok", False):
            parameters = envelope.get("parameters") or {}
            retry_after = parameters.get("retry_after")
            raise TelegramError(
                str(envelope.get("description") or f"{method} failed"),
                code=envelope.get("error_code"),
                retry_after=float(retry_after) if retry_after is not None else None,
            )
        return envelope.get("result")

    # --------------------------------------------------------------- methods
    def get_updates(
        self,
        *,
        offset: int | None = None,
        timeout: int = 25,
        limit: int = 100,
        allowed_updates: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout, "limit": limit}
        if offset is not None:
            payload["offset"] = offset
        payload["allowed_updates"] = list(
            allowed_updates or ("message", "callback_query")
        )
        result = self.call("getUpdates", payload)
        return list(result or [])

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: Mapping[str, Any] | None = None,
        disable_notification: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "disable_notification": disable_notification,
        }
        if reply_markup is not None:
            payload["reply_markup"] = dict(reply_markup)
        return dict(self.call("sendMessage", payload) or {})

    def edit_message_text(
        self,
        chat_id: int | str,
        message_id: int,
        text: str,
        *,
        reply_markup: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        }
        if reply_markup is not None:
            payload["reply_markup"] = dict(reply_markup)
        return dict(self.call("editMessageText", payload) or {})

    def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> bool:
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text is not None:
            payload["text"] = text
        if show_alert:
            payload["show_alert"] = True
        self.call("answerCallbackQuery", payload)
        return True

    def set_my_commands(
        self, commands: Sequence[Mapping[str, str]]
    ) -> bool:
        payload = {"commands": [dict(item) for item in commands]}
        self.call("setMyCommands", payload)
        return True

    def close(self) -> None:
        close = getattr(self._transport, "close", None)
        if callable(close):
            close()


__all__ = [
    "BotClient",
    "HttpTransport",
    "TelegramError",
    "Transport",
]

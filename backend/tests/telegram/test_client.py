from __future__ import annotations

import json

import httpx
import pytest

from backend.telegram.client import BotClient, HttpTransport, TelegramError


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.responses: dict[str, dict] = {}

    def __call__(self, method, payload):
        self.calls.append((method, dict(payload)))
        if method in self.responses:
            return self.responses[method]
        if method in {"sendMessage", "editMessageText"}:
            return {"ok": True, "result": {"message_id": 1}}
        return {"ok": True, "result": True}


def test_get_updates_payload_and_result():
    recorder = Recorder()
    recorder.responses["getUpdates"] = {
        "ok": True,
        "result": [{"update_id": 9, "message": {"text": "/start"}}],
    }
    client = BotClient("token", transport=recorder)

    updates = client.get_updates(offset=5, timeout=7, limit=3)

    assert updates == [{"update_id": 9, "message": {"text": "/start"}}]
    method, payload = recorder.calls[0]
    assert method == "getUpdates"
    assert payload["offset"] == 5
    assert payload["timeout"] == 7
    assert payload["limit"] == 3
    assert payload["allowed_updates"] == ["message", "callback_query"]


def test_send_edit_answer_and_commands():
    recorder = Recorder()
    client = BotClient("token", transport=recorder)

    client.send_message(
        10, "hello", reply_markup={"inline_keyboard": [[{"text": "x"}]]}
    )
    client.edit_message_text(10, 55, "edited")
    client.answer_callback_query("cb1", text="ok", show_alert=True)
    client.set_my_commands([{"command": "start", "description": "Start"}])

    methods = [name for name, _ in recorder.calls]
    assert methods == [
        "sendMessage",
        "editMessageText",
        "answerCallbackQuery",
        "setMyCommands",
    ]
    assert recorder.calls[0][1]["chat_id"] == 10
    assert recorder.calls[0][1]["reply_markup"]["inline_keyboard"][0][0]["text"] == "x"
    assert recorder.calls[1][1] == {"chat_id": 10, "message_id": 55, "text": "edited"}
    assert recorder.calls[2][1]["show_alert"] is True
    assert recorder.calls[3][1]["commands"][0]["command"] == "start"


def test_telegram_error_carries_code_and_retry_after():
    recorder = Recorder()
    recorder.responses["sendMessage"] = {
        "ok": False,
        "error_code": 429,
        "description": "Too Many Requests: retry after 3",
        "parameters": {"retry_after": 3},
    }
    client = BotClient("token", transport=recorder)

    with pytest.raises(TelegramError) as caught:
        client.send_message(1, "hi")

    assert caught.value.code == 429
    assert caught.value.retry_after == 3.0
    assert "Too Many Requests" in str(caught.value)


def test_http_transport_posts_to_bot_url():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "POST"
        assert request.url.path == "/bot12345/sendMessage"
        body = json.loads(request.content)
        assert body["chat_id"] == 7
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    transport = HttpTransport("12345", http_client=http)
    client = BotClient("12345", transport=transport)

    result = client.send_message(7, "hello")

    assert result["message_id"] == 1
    assert len(seen) == 1


def test_http_transport_reports_network_failure_without_leaking_the_token():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = BotClient(
        "SUPER-SECRET-TOKEN", transport=HttpTransport("SUPER-SECRET-TOKEN", http_client=http)
    )

    with pytest.raises(TelegramError) as caught:
        client.get_updates()

    assert "transport failed" in str(caught.value)
    assert "SUPER-SECRET-TOKEN" not in str(caught.value)

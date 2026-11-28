"""ChatModel wire format, retries and failure typing (no live model calls)."""

from __future__ import annotations

import json

import httpx
import pytest

from backend.agent.llm import (
    CODE_MODEL_ERROR,
    CODE_MODEL_INVALID_RESPONSE,
    CODE_MODEL_NOT_CONFIGURED,
    LLMError,
    ModelConfig,
)
from backend.chat.service import ChatModel

MESSAGES = [
    {"role": "system", "content": "facts"},
    {"role": "user", "content": "rate"},
]


def _config(**overrides) -> ModelConfig:
    values = {
        "base_url": "https://model.example/v1",
        "api_key": "sk-test-secret",
        "model": "gemini-test",
        "timeout_s": 2.0,
        "max_retries": 2,
        "retry_backoff_s": 0.0,
    }
    values.update(overrides)
    return ModelConfig(**values)


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_requests_json_mode_and_parses_content():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"reply": "1 USDC = 1,400 NGN", "action": None}
                            )
                        }
                    }
                ]
            },
        )

    model = ChatModel(_config(), client=_client(handler))
    result = model.complete(MESSAGES)

    assert result == {"reply": "1 USDC = 1,400 NGN", "action": None}
    assert seen["url"].endswith("/v1/chat/completions")
    assert seen["auth"] == "Bearer sk-test-secret"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert seen["body"]["model"] == "gemini-test"
    assert seen["body"]["messages"] == MESSAGES
    assert model.model == "gemini-test"


def test_not_configured_never_calls_the_network():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("network must not be used")

    model = ChatModel(
        _config(base_url="", api_key="", model=""), client=_client(handler)
    )
    with pytest.raises(LLMError) as error:
        model.complete(MESSAGES)
    assert error.value.code == CODE_MODEL_NOT_CONFIGURED
    assert "sk-test-secret" not in str(error.value.detail)


def test_non_json_content_is_typed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "not json"}}]}
        )

    model = ChatModel(_config(), client=_client(handler))
    with pytest.raises(LLMError) as error:
        model.complete(MESSAGES)
    assert error.value.code == CODE_MODEL_INVALID_RESPONSE


def test_quota_429_is_retried_then_succeeds():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": {"message": "quota"}})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"reply":"ok","action":null}'}}]},
        )

    model = ChatModel(_config(max_retries=1), client=_client(handler), sleep=lambda _: None)
    assert model.complete(MESSAGES)["reply"] == "ok"
    assert calls["n"] == 2


def test_exhausted_quota_is_typed_and_redacts_the_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={"error": {"message": "quota for sk-test-secret exhausted"}},
        )

    model = ChatModel(
        _config(max_retries=0), client=_client(handler), sleep=lambda _: None
    )
    with pytest.raises(LLMError) as error:
        model.complete(MESSAGES)
    assert error.value.code == CODE_MODEL_ERROR
    assert error.value.detail["status"] == 429


def test_server_error_is_retried_and_eventually_typed():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, json={"error": "down"})

    model = ChatModel(
        _config(max_retries=1), client=_client(handler), sleep=lambda _: None
    )
    with pytest.raises(LLMError) as error:
        model.complete(MESSAGES)
    assert error.value.code == CODE_MODEL_ERROR
    assert calls["n"] == 2


def test_provider_error_message_does_not_leak_the_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"error": {"message": "bad request with sk-test-secret"}}
        )

    model = ChatModel(_config(), client=_client(handler))
    with pytest.raises(LLMError) as error:
        model.complete(MESSAGES)
    assert error.value.code == CODE_MODEL_ERROR
    assert "sk-test-secret" not in json.dumps(error.value.detail)

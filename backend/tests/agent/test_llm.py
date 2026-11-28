"""Tests for the OpenAI-compatible tool-calling client. No network."""

from __future__ import annotations

import json

import httpx
import pytest

from backend.agent.llm import (
    CODE_MODEL_ERROR,
    CODE_MODEL_INVALID_TOOL_CALL,
    CODE_MODEL_MALFORMED_FUNCTION_CALL,
    CODE_MODEL_MULTIPLE_TOOL_CALLS,
    CODE_MODEL_NOT_CONFIGURED,
    CODE_MODEL_NO_TOOL_CALL,
    CODE_MODEL_QUOTA,
    LLMClient,
    LLMError,
    ModelConfig,
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "pay_vault",
            "description": "pay",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]
MESSAGES = [{"role": "user", "content": "decide"}]


def _client(handler, *, sleep=None, **overrides):
    config = ModelConfig(
        base_url="https://example.test/v1",
        api_key="super-secret-key",
        model="test-model",
        **overrides,
    )
    return LLMClient(
        config,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleep,
    )


def _completion(message: dict) -> dict:
    return {"choices": [{"message": message, "finish_reason": "tool_calls"}]}


def test_missing_configuration_raises_before_any_request():
    calls = []

    def handler(request):  # pragma: no cover - must not run
        calls.append(request)
        return httpx.Response(200, json={})

    client = LLMClient(
        ModelConfig(base_url="", api_key="", model=""),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)
    assert caught.value.code == CODE_MODEL_NOT_CONFIGURED
    assert calls == []


def test_parses_one_tool_call_and_posts_to_chat_completions():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=_completion(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "pay_vault",
                                "arguments": '{"payee_id":"p1","amount_usdc":"0.1"}',
                            },
                        }
                    ],
                }
            ),
        )

    client = _client(handler)
    call = client.complete(MESSAGES, TOOLS, tool_choice="required")

    assert call.name == "pay_vault"
    assert call.arguments == {"payee_id": "p1", "amount_usdc": "0.1"}
    assert call.model == "test-model"
    assert seen["url"] == "https://example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer super-secret-key"
    assert seen["body"]["model"] == "test-model"
    assert seen["body"]["tool_choice"] == "required"
    assert seen["body"]["tools"] == TOOLS
    assert seen["body"]["max_tokens"] == 400


def test_plain_text_answer_is_not_a_decision():
    client = _client(
        lambda request: httpx.Response(
            200, json=_completion({"role": "assistant", "content": "send 1000 USDC"})
        )
    )
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)
    assert caught.value.code == CODE_MODEL_NO_TOOL_CALL


def test_malformed_function_call_is_typed():
    client = _client(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": None},
                        "finish_reason": "MALFORMED_FUNCTION_CALL",
                    }
                ]
            },
        )
    )
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)
    assert caught.value.code == CODE_MODEL_MALFORMED_FUNCTION_CALL
    assert caught.value.detail["finish_reason"] == "MALFORMED_FUNCTION_CALL"


def test_invalid_json_arguments_are_rejected():
    client = _client(
        lambda request: httpx.Response(
            200,
            json=_completion(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "pay_vault", "arguments": "{oops"},
                        }
                    ],
                }
            ),
        )
    )
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)
    assert caught.value.code == CODE_MODEL_INVALID_TOOL_CALL


def test_two_tool_calls_are_rejected_because_the_agent_runs_one_action():
    call = {
        "id": "call",
        "type": "function",
        "function": {"name": "pay_vault", "arguments": "{}"},
    }
    client = _client(
        lambda request: httpx.Response(
            200,
            json=_completion({"role": "assistant", "tool_calls": [call, call]}),
        )
    )
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)
    assert caught.value.code == CODE_MODEL_MULTIPLE_TOOL_CALLS


def test_http_error_is_typed_and_redacts_the_key():
    client = _client(
        lambda request: httpx.Response(
            401,
            json={"error": {"message": "bad key super-secret-key"}},
        )
    )
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)
    assert caught.value.code == CODE_MODEL_ERROR
    assert "super-secret-key" not in json.dumps(caught.value.to_dict())


def _retryable_completion():
    return _completion(
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "pay_vault", "arguments": "{}"},
                }
            ],
        }
    )


def test_503_then_200_succeeds_with_one_retry():
    calls: list[int] = []
    delays: list[float] = []
    bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        bodies.append(request.content)
        if len(calls) == 1:
            return httpx.Response(503, json={"error": {"message": "overloaded"}})
        return httpx.Response(200, json=_retryable_completion())

    client = _client(handler, sleep=delays.append)
    call = client.complete(MESSAGES, TOOLS)

    assert call.name == "pay_vault"
    assert len(calls) == 2
    assert delays == [0.5]
    assert bodies[0] == bodies[1]  # the same decision payload is retried


def test_429_is_retried_like_5xx():
    calls: list[int] = []
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(200, json=_retryable_completion())

    client = _client(handler, sleep=delays.append)
    assert client.complete(MESSAGES, TOOLS).name == "pay_vault"
    assert len(calls) == 2
    assert delays == [0.5]


def test_quota_429_is_not_retried_and_surfaces_retry_after():
    calls: list[int] = []
    delays: list[float] = []
    message = (
        "You exceeded your current quota. Please retry in 17h."
    )

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            429,
            json={"error": {"code": 429, "message": message, "status": "RESOURCE_EXHAUSTED"}},
        )

    client = _client(handler, sleep=delays.append)
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)

    assert caught.value.code == CODE_MODEL_QUOTA
    assert caught.value.detail == {
        "status": 429,
        "retry_after_s": 61200,
        "message": message,
    }
    assert len(calls) == 1
    assert delays == []


def test_quota_marker_daily_is_not_retried():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            429,
            json={"error": {"message": "Daily request limit reached"}},
        )

    client = _client(handler, sleep=lambda _: None)
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)
    assert caught.value.code == CODE_MODEL_QUOTA
    assert len(calls) == 1


def test_short_429_with_small_retry_after_retries():
    calls: list[int] = []
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(
                429,
                headers={"retry-after": "1"},
                json={"error": {"message": "slow down"}},
            )
        return httpx.Response(200, json=_retryable_completion())

    client = _client(handler, sleep=delays.append)
    assert client.complete(MESSAGES, TOOLS).name == "pay_vault"
    assert len(calls) == 2
    assert delays == [0.5]


def test_short_429_retries_are_capped():
    calls: list[int] = []
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, json={"error": {"message": "slow down"}})

    client = _client(handler, sleep=delays.append, max_retries=3)
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)

    assert caught.value.code == CODE_MODEL_ERROR
    assert caught.value.detail == {
        "status": 429,
        "attempts": 3,
        "statuses": [429, 429, 429],
    }
    assert len(calls) == 3
    assert delays == [0.5, 1.0]


def test_persistent_503_exhausts_retries_with_typed_detail():
    calls: list[int] = []
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, json={"error": {"message": "overloaded"}})

    client = _client(handler, sleep=delays.append, max_retries=3)
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)

    assert caught.value.code == CODE_MODEL_ERROR
    assert caught.value.detail == {
        "status": 503,
        "attempts": 4,
        "statuses": [503, 503, 503, 503],
    }
    assert len(calls) == 4
    assert delays == [0.5, 1.0, 2.0]


def test_max_retries_zero_makes_one_attempt():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, json={})

    client = _client(handler, sleep=lambda _: None, max_retries=0)
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)
    assert caught.value.detail == {
        "status": 503,
        "attempts": 1,
        "statuses": [503],
    }
    assert len(calls) == 1


def test_400_is_not_retried():
    calls: list[int] = []
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    client = _client(handler, sleep=delays.append)
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)

    assert caught.value.code == CODE_MODEL_ERROR
    assert caught.value.detail["status"] == 400
    assert len(calls) == 1
    assert delays == []


def test_timeout_behavior_is_unchanged_and_not_retried():
    calls: list[int] = []
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.TimeoutException("slow")

    client = _client(handler, sleep=delays.append)
    with pytest.raises(LLMError) as caught:
        client.complete(MESSAGES, TOOLS)

    assert caught.value.code == CODE_MODEL_ERROR
    assert "timed out" in caught.value.message
    assert len(calls) == 1
    assert delays == []


def test_retry_env_parsing_allows_zero():
    config = ModelConfig.from_env(
        {
            "MODEL_API_BASE_URL": "https://example.test/v1",
            "MODEL_API_KEY": "x",
            "MODEL_NAME": "m",
            "MODEL_MAX_RETRIES": "0",
            "MODEL_RETRY_BACKOFF_S": "0",
        }
    )
    assert config.max_retries == 0
    assert config.retry_backoff_s == 0.0
    assert config.configured is True


def test_retry_defaults_are_three_and_half_a_second():
    config = ModelConfig.from_env(
        {
            "MODEL_API_BASE_URL": "https://example.test/v1",
            "MODEL_API_KEY": "x",
            "MODEL_NAME": "m",
        }
    )
    assert config.max_retries == 3
    assert config.retry_backoff_s == 0.5


"""POST /v1/chat and GET /v1/chat/history over the composed API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.agent.llm import CODE_MODEL_NOT_CONFIGURED, LLMError
from backend.chat import install
from backend.chat.service import MODEL_UNAVAILABLE

from chat_support import (
    DEV_HEADERS,
    OTHER_HEADERS,
    FakeLLM,
    build_app,
    build_client,
)


def quote_payload(payee_id: str) -> dict:
    return {
        "reply": "Ready.",
        "action": {"type": "quote", "payee_id": payee_id, "amount_usdc": "0.1"},
    }


def test_auth_is_required(client):
    response = client.post("/v1/chat", json={"message": "rate"})
    assert response.status_code == 401
    assert response.json()["code"] == "AUTH"


def test_chat_returns_the_contract_shape(
    config, store, chat_store, desk, ada, rule
):
    with build_client(
        config, store, chat_store, desk, FakeLLM(quote_payload(ada.id))
    ) as http:
        response = http.post(
            "/v1/chat", json={"message": "pay Ada 0.1"}, headers=DEV_HEADERS
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["conversation_id"].startswith("conv_")
    assert body["reply"]
    assert body["action"]["type"] == "quote"
    assert body["action"]["payee_id"] == ada.id
    assert body["action"]["amount_usdc"] == "0.1"
    assert body["model"] == "fake-gemini"
    assert store.payouts.count() == 0


def test_deterministic_command_through_http(client):
    response = client.post(
        "/v1/chat", json={"message": "rate"}, headers=DEV_HEADERS
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["action"] is None
    assert body["model"] is None
    assert "1,400" in body["reply"]


def test_history_round_trip_and_payer_scoping(client):
    first = client.post(
        "/v1/chat", json={"message": "rate"}, headers=DEV_HEADERS
    ).json()
    cid = first["conversation_id"]
    client.post(
        "/v1/chat",
        json={"message": "help", "conversation_id": cid},
        headers=DEV_HEADERS,
    )

    response = client.get(
        "/v1/chat/history",
        params={"conversation_id": cid},
        headers=DEV_HEADERS,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["conversation_id"] == cid
    assert [item["role"] for item in body["messages"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert body["messages"][0]["content"] == "rate"

    other = client.get(
        "/v1/chat/history",
        params={"conversation_id": cid},
        headers=OTHER_HEADERS,
    )
    assert other.status_code == 200
    assert other.json()["messages"] == []


def test_history_requires_auth(client):
    response = client.get(
        "/v1/chat/history", params={"conversation_id": "conv_abcdef"}
    )
    assert response.status_code == 401


def test_history_rejects_a_bad_conversation_id(client):
    response = client.get(
        "/v1/chat/history",
        params={"conversation_id": "not-a-conversation"},
        headers=DEV_HEADERS,
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_chat_rejects_a_bad_conversation_id(client):
    response = client.post(
        "/v1/chat",
        json={"message": "rate", "conversation_id": "nope"},
        headers=DEV_HEADERS,
    )
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION"


def test_model_unavailable_is_typed_and_actionless(
    config, store, chat_store, desk
):
    error = LLMError(CODE_MODEL_NOT_CONFIGURED, "model is not configured")
    with build_client(
        config, store, chat_store, desk, FakeLLM(error=error)
    ) as http:
        response = http.post(
            "/v1/chat", json={"message": "pay Ada 0.1"}, headers=DEV_HEADERS
        )
    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False
    assert body["code"] == MODEL_UNAVAILABLE
    assert body["action"] is None
    assert body["model"] is None
    assert body["reply"]
    assert body["conversation_id"].startswith("conv_")


def test_empty_message_is_a_validation_error(client):
    response = client.post("/v1/chat", json={"message": ""}, headers=DEV_HEADERS)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION"


def test_install_is_idempotent(config, store, chat_store, desk):
    app = build_app(config, store, chat_store, desk, FakeLLM())
    service = app.state.chat_service
    before = len(app.routes)
    again = install(app, chat_store=chat_store, llm=FakeLLM())

    assert again is service
    assert len(app.routes) == before
    assert app.state.chat_mounted is True

    with TestClient(app, client=("127.0.0.1", 51234)) as http:
        response = http.post(
            "/v1/chat", json={"message": "rate"}, headers=DEV_HEADERS
        )
    assert response.status_code == 200


def test_conversation_persists_across_turns_without_a_supplied_id(client):
    first = client.post(
        "/v1/chat",
        json={"message": "pay Ada 0.1"},
        headers=DEV_HEADERS,
    ).json()
    # The default FakeLLM returns no action; this test is about the id only.
    cid = first["conversation_id"]
    second = client.post(
        "/v1/chat",
        json={"message": "help", "conversation_id": cid},
        headers=DEV_HEADERS,
    ).json()
    assert second["conversation_id"] == cid

    history = client.get(
        "/v1/chat/history",
        params={"conversation_id": cid},
        headers=DEV_HEADERS,
    ).json()["messages"]
    assert len(history) == 4

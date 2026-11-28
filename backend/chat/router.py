"""HTTP surface for the conversational agent.

    POST /v1/chat              authenticated turn; returns a reply + action card
    GET  /v1/chat/history      ?conversation_id=...; the caller's own transcript

Auth is B1's :func:`backend.api.deps.get_payer` (SIWS bearer, bot service
headers, or the local dev header). Mount with ``install(app)``; it is
idempotent. The chat never moves money: the action card is confirmed by the
browser or bot through ``POST /v1/quotes`` / ``POST /v1/payouts`` /
``POST /v1/rules`` as usual.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..agent.llm import ModelConfig
from ..api.deps import get_payer
from ..config import Config, load_config
from ..core.store import Store
from .service import (
    MAX_MESSAGE_CHARS,
    MODEL_UNAVAILABLE,
    ChatError,
    ChatResult,
    ChatService,
)
from .store import ChatMessageStore

router = APIRouter(prefix="/v1/chat", tags=["chat"])

_ERROR_STATUS = {
    "VALIDATION": 400,
    "NOT_FOUND": 404,
    "MODEL_UNAVAILABLE": 503,
}


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    conversation_id: str | None = Field(default=None, max_length=80)


def _service(request: Request) -> ChatService:
    service = getattr(request.app.state, "chat_service", None)
    if isinstance(service, ChatService):
        return service

    # A host that only called ``include_router`` still gets a working service.
    config: Config | None = getattr(request.app.state, "config", None)
    if not isinstance(config, Config):
        config = load_config()
    store: Store | None = getattr(request.app.state, "store", None)
    if store is None:
        store = Store(config.db)
    service = ChatService(
        store,
        config,
        chat_store=ChatMessageStore(config.db),
        desk=getattr(request.app.state, "desk", None),
    )
    request.app.state.chat_store = service.chat
    request.app.state.chat_service = service
    return service


def _error(exc: ChatError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status,
        content=exc.to_dict(),
        headers={"Cache-Control": "no-store"},
    )


def _result_response(result: ChatResult) -> JSONResponse:
    status = 200
    if not result.ok and result.code == MODEL_UNAVAILABLE:
        status = 503
    return JSONResponse(
        status_code=status,
        content=result.to_dict(),
        headers={"Cache-Control": "no-store"},
    )


@router.post("")
def chat(
    request: Request,
    body: ChatRequest = Body(...),
    payer: str = Depends(get_payer),
) -> Any:
    try:
        result = _service(request).handle(
            payer, body.message, body.conversation_id
        )
    except ChatError as exc:
        return _error(exc)
    return _result_response(result)


@router.get("/history")
def chat_history(
    request: Request,
    conversation_id: str = Query(..., min_length=1, max_length=80),
    limit: int = Query(default=50, ge=1, le=200),
    payer: str = Depends(get_payer),
) -> Any:
    try:
        messages = _service(request).history(
            payer, conversation_id, limit=limit
        )
    except ChatError as exc:
        return _error(exc)
    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "conversation_id": str(conversation_id).strip(),
            "messages": messages,
        },
        headers={"Cache-Control": "no-store"},
    )


def install(
    app: Any,
    *,
    chat_store: ChatMessageStore | None = None,
    llm: Any | None = None,
    model_config: ModelConfig | None = None,
) -> ChatService:
    """Attach the chat router and service to ``app`` exactly once."""

    existing = getattr(app.state, "chat_service", None)
    if getattr(app.state, "chat_mounted", False) and isinstance(
        existing, ChatService
    ):
        return existing

    config: Config | None = getattr(app.state, "config", None)
    if not isinstance(config, Config):
        config = load_config()

    store: Store | None = getattr(app.state, "store", None)
    if store is None:
        store = Store(config.db)

    messages = chat_store if chat_store is not None else ChatMessageStore(config.db)
    service = ChatService(
        store,
        config,
        chat_store=messages,
        desk=getattr(app.state, "desk", None),
        llm=llm,
        model_config=model_config,
    )
    app.state.chat_store = messages
    app.state.chat_service = service
    app.include_router(router)
    app.state.chat_mounted = True
    return service


__all__ = ["ChatRequest", "install", "router"]

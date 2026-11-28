"""Conversational agent for NairaRail.

The model turns a sentence into one of five action **cards**; it never quotes,
pays, creates a rule or changes state. Deterministic commands (``rate``,
``rules``, ``payees``, ``receipts``, ``help``) never call a model.

Mount with::

    from backend.chat import install
    install(app)
"""

from __future__ import annotations

from .router import install, router
from .service import ChatError, ChatModel, ChatResult, ChatService
from .store import ChatMessage, ChatMessageStore

__all__ = [
    "ChatError",
    "ChatMessage",
    "ChatMessageStore",
    "ChatModel",
    "ChatResult",
    "ChatService",
    "install",
    "router",
]

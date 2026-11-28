"""OpenAI-compatible chat completion client with tool calling.

The agent deliberately has a very small model surface: one chat completion
request, one tool call back. The model cannot return free-form money
instructions that the agent would parse; it must choose a declared function and
the agent validates its arguments.

Configuration is read from the environment:

``MODEL_PROVIDER``
    Informational provider name (default ``"openai-compatible"``).
``MODEL_API_BASE_URL``
    Base URL of the OpenAI-compatible API. ``/chat/completions`` is appended
    unless the URL already ends in it.
``MODEL_API_KEY``
    Bearer token. Never logged, never returned in an error.
``MODEL_NAME``
    Model identifier.
``MODEL_MAX_OUTPUT_TOKENS``
    Optional positive integer (default 400).
``MODEL_TIMEOUT_S``
    Optional positive float (default 20).
``MODEL_MAX_RETRIES``
    Retries for HTTP 429/5xx only (default 3). ``0`` disables retries.
``MODEL_RETRY_BACKOFF_S``
    Base backoff in seconds (default 0.5): 0.5, 1, 2, ... per retry.

If the base URL, key or model is missing, :meth:`LLMClient.complete` raises
``MODEL_NOT_CONFIGURED`` **before** any network call. It never fabricates an
answer or a tool call. Only HTTP 429 and 5xx are retried; other 4xx, timeouts
and transport errors fail immediately. A 429 whose message says ``quota``,
``daily`` or ``retry in`` is a quota exhaustion and raises ``MODEL_QUOTA``
immediately with no retry. Short 429s are capped separately from 5xx retries.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import httpx

try:  # the repo .env is the normal local source; a real env still wins
    from dotenv import load_dotenv as _load_dotenv
except ImportError:  # pragma: no cover - dependency is declared in requirements
    _load_dotenv = None


def _load_repo_env() -> None:
    if _load_dotenv is None:
        return
    env_path = Path(__file__).resolve().parents[2] / ".env"
    if env_path.is_file():
        try:
            _load_dotenv(env_path, override=False)
        except Exception:  # pragma: no cover - a broken .env is not fatal
            pass


_load_repo_env()

CODE_MODEL_NOT_CONFIGURED = "MODEL_NOT_CONFIGURED"
CODE_MODEL_ERROR = "MODEL_ERROR"
CODE_MODEL_INVALID_RESPONSE = "MODEL_INVALID_RESPONSE"
CODE_MODEL_NO_TOOL_CALL = "MODEL_NO_TOOL_CALL"
CODE_MODEL_INVALID_TOOL_CALL = "MODEL_INVALID_TOOL_CALL"
CODE_MODEL_MULTIPLE_TOOL_CALLS = "MODEL_MULTIPLE_TOOL_CALLS"
CODE_MODEL_MALFORMED_FUNCTION_CALL = "MALFORMED_FUNCTION_CALL"
CODE_MODEL_QUOTA = "MODEL_QUOTA"

DEFAULT_BASE_URL = ""
DEFAULT_MAX_OUTPUT_TOKENS = 400
DEFAULT_TIMEOUT_S = 20.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_S = 0.5
# A short 429 may be a per-minute limit; a daily quota must never be retried.
MAX_RATE_LIMIT_RETRIES = 2
RATE_LIMIT_MAX_RETRY_AFTER_S = 60
_QUOTA_MARKERS = ("quota", "daily", "retry in")
_DURATION_PATTERNS = (
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours)\b", re.IGNORECASE), 3600),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:m|min|mins|minute|minutes)\b", re.IGNORECASE), 60),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)\b", re.IGNORECASE), 1),
)


class LLMError(Exception):
    """A typed model failure. ``code`` is from the agent's error vocabulary."""

    def __init__(self, code: str, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "code": self.code, "message": self.message}
        if self.detail is not None:
            out["detail"] = self.detail
        return out

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"LLMError(code={self.code!r}, message={self.message!r})"


@dataclass(frozen=True)
class ModelConfig:
    """Resolved model configuration."""

    provider: str = "openai-compatible"
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    model: str = ""
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_retries: int = DEFAULT_MAX_RETRIES
    retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ModelConfig":
        env = os.environ if env is None else env

        def _text(name: str, default: str = "") -> str:
            return str(env.get(name, default) or default).strip()

        def _int(name: str, default: int) -> int:
            raw = _text(name, str(default))
            try:
                value = int(raw)
            except (TypeError, ValueError):
                return default
            return value if value > 0 else default

        def _nonneg_int(name: str, default: int) -> int:
            raw = _text(name, str(default))
            try:
                value = int(raw)
            except (TypeError, ValueError):
                return default
            return value if value >= 0 else default

        def _float(name: str, default: float) -> float:
            raw = _text(name, str(default))
            try:
                value = float(raw)
            except (TypeError, ValueError):
                return default
            return value if value > 0 else default

        def _nonneg_float(name: str, default: float) -> float:
            raw = _text(name, str(default))
            try:
                value = float(raw)
            except (TypeError, ValueError):
                return default
            return value if value >= 0 else default

        return cls(
            provider=_text("MODEL_PROVIDER", "openai-compatible") or "openai-compatible",
            base_url=_text("MODEL_API_BASE_URL", DEFAULT_BASE_URL),
            api_key=_text("MODEL_API_KEY", ""),
            model=_text("MODEL_NAME", ""),
            max_output_tokens=_int("MODEL_MAX_OUTPUT_TOKENS", DEFAULT_MAX_OUTPUT_TOKENS),
            timeout_s=_float("MODEL_TIMEOUT_S", DEFAULT_TIMEOUT_S),
            max_retries=_nonneg_int("MODEL_MAX_RETRIES", DEFAULT_MAX_RETRIES),
            retry_backoff_s=_nonneg_float(
                "MODEL_RETRY_BACKOFF_S", DEFAULT_RETRY_BACKOFF_S
            ),
        )

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)

    @property
    def chat_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def public_dict(self) -> dict[str, Any]:
        """Safe for journals: no key, no token."""
        return {
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "max_output_tokens": self.max_output_tokens,
            "timeout_s": self.timeout_s,
            "max_retries": self.max_retries,
            "retry_backoff_s": self.retry_backoff_s,
        }


@dataclass(frozen=True)
class ToolCall:
    """One validated tool call chosen by the model."""

    name: str
    arguments: dict[str, Any]
    call_id: str | None = None
    model: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "arguments": dict(self.arguments),
            "call_id": self.call_id,
            "model": self.model,
        }


def _redact(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "<redacted>")
    return text


def _body_message(body: Any) -> str:
    """Extract the provider's human message from an error envelope."""
    if not isinstance(body, Mapping):
        return ""
    error = body.get("error")
    if isinstance(error, Mapping):
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
        status = error.get("status")
        if isinstance(status, str) and status.strip():
            return status.strip()
    elif isinstance(error, str) and error.strip():
        return error.strip()
    message = body.get("message")
    if isinstance(message, str) and message.strip():
        return message.strip()
    return ""


def _response_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text.strip()[:500]
    message = _body_message(body)
    return (message or response.text.strip())[:500]


def _duration_from_text(text: str) -> int | None:
    """Parse a short duration such as ``17h34m`` into seconds."""
    if not text:
        return None
    total = 0.0
    found = False
    for pattern, multiplier in _DURATION_PATTERNS:
        match = pattern.search(text)
        if match:
            total += float(match.group(1)) * multiplier
            found = True
    return int(round(total)) if found else None


def _retry_after_seconds(response: httpx.Response, message: str) -> int | None:
    """Seconds to wait from ``Retry-After`` or the provider's message."""
    header = response.headers.get("retry-after")
    if header:
        text = header.strip()
        try:
            return max(0, int(float(text)))
        except ValueError:
            try:
                when = parsedate_to_datetime(text)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                delta = (when - datetime.now(timezone.utc)).total_seconds()
                return max(0, int(round(delta)))
            except (TypeError, ValueError, OverflowError):
                pass
        from_header = _duration_from_text(text)
        if from_header is not None:
            return from_header
    return _duration_from_text(message)


def _is_quota_message(message: str) -> bool:
    text = (message or "").casefold()
    return any(marker in text for marker in _QUOTA_MARKERS)


def _extract_tool_call(
    body: Mapping[str, Any], *, model: str, secret: str
) -> ToolCall:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMError(
            CODE_MODEL_INVALID_RESPONSE,
            "model returned no choices",
            {"model": model},
        )
    choice = choices[0]
    message = choice.get("message") if isinstance(choice, Mapping) else None
    if not isinstance(message, Mapping):
        raise LLMError(
            CODE_MODEL_INVALID_RESPONSE,
            "model returned no message",
            {"model": model},
        )

    calls = message.get("tool_calls")
    if not isinstance(calls, list) or not calls:
        # A plain-text answer is not a decision. The agent fails closed.
        finish_reason = str(choice.get("finish_reason") or "")
        if finish_reason.upper() == "MALFORMED_FUNCTION_CALL":
            raise LLMError(
                CODE_MODEL_MALFORMED_FUNCTION_CALL,
                "model returned MALFORMED_FUNCTION_CALL; the agent will hold",
                {"model": model, "finish_reason": finish_reason},
            )
        content = message.get("content")
        raise LLMError(
            CODE_MODEL_NO_TOOL_CALL,
            "model did not choose a tool; the agent will hold",
            {
                "model": model,
                "finish_reason": choice.get("finish_reason"),
                "content_preview": _redact(str(content or ""), secret)[:200],
            },
        )
    if len(calls) > 1:
        raise LLMError(
            CODE_MODEL_MULTIPLE_TOOL_CALLS,
            "model chose more than one tool; the agent runs at most one action",
            {"model": model, "count": len(calls)},
        )

    call = calls[0]
    function = call.get("function") if isinstance(call, Mapping) else None
    if not isinstance(function, Mapping):
        raise LLMError(
            CODE_MODEL_INVALID_TOOL_CALL,
            "tool call has no function",
            {"model": model},
        )
    name = function.get("name")
    if not isinstance(name, str) or not name.strip():
        raise LLMError(
            CODE_MODEL_INVALID_TOOL_CALL,
            "tool call has no function name",
            {"model": model},
        )

    raw_arguments = function.get("arguments", {})
    if isinstance(raw_arguments, str):
        text = raw_arguments.strip()
        if not text:
            arguments: Any = {}
        else:
            try:
                arguments = json.loads(text)
            except json.JSONDecodeError as exc:
                raise LLMError(
                    CODE_MODEL_INVALID_TOOL_CALL,
                    "tool arguments are not valid JSON",
                    {"model": model, "error": str(exc)},
                ) from None
    elif isinstance(raw_arguments, Mapping):
        arguments = dict(raw_arguments)
    else:
        raise LLMError(
            CODE_MODEL_INVALID_TOOL_CALL,
            "tool arguments must be a JSON object",
            {"model": model},
        )
    if not isinstance(arguments, dict):
        raise LLMError(
            CODE_MODEL_INVALID_TOOL_CALL,
            "tool arguments must be a JSON object",
            {"model": model},
        )

    call_id = call.get("id") if isinstance(call.get("id"), str) else None
    return ToolCall(
        name=name.strip(),
        arguments=arguments,
        call_id=call_id,
        model=model,
    )


class LLMClient:
    """Minimal OpenAI-compatible chat completion client.

    ``client`` accepts an ``httpx.Client`` for tests. The client is never asked
    to follow redirects away from the configured base URL.
    """

    def __init__(
        self,
        config: ModelConfig | None = None,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config or ModelConfig.from_env()
        self._owns_client = client is None
        self._client = client
        self._sleep = sleep or time.sleep

    # ------------------------------------------------------------------ request
    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        *,
        tool_choice: str = "auto",
        temperature: float = 0.0,
    ) -> ToolCall:
        """Ask for exactly one tool call or raise :class:`LLMError`."""
        if not self.config.configured:
            missing = [
                name
                for name, value in (
                    ("MODEL_API_BASE_URL", self.config.base_url),
                    ("MODEL_API_KEY", self.config.api_key),
                    ("MODEL_NAME", self.config.model),
                )
                if not value
            ]
            raise LLMError(
                CODE_MODEL_NOT_CONFIGURED,
                "model is not configured; refusing to invent a decision",
                {"missing": missing, "provider": self.config.provider},
            )

        payload = {
            "model": self.config.model,
            "messages": list(messages),
            "tools": list(tools),
            "tool_choice": tool_choice,
            "temperature": temperature,
            "max_tokens": int(self.config.max_output_tokens),
        }
        headers = {
            "authorization": f"Bearer {self.config.api_key}",
            "content-type": "application/json",
            "accept": "application/json",
        }

        client = self._client
        owned = False
        if client is None:
            client = httpx.Client(timeout=self.config.timeout_s)
            owned = True

        attempts = 0
        statuses: list[int] = []
        retries_used = 0
        try:
            while True:
                attempts += 1
                try:
                    response = client.post(
                        self.config.chat_url, json=payload, headers=headers
                    )
                except httpx.TimeoutException as exc:
                    # A timeout is not an HTTP status: retrying it would double
                    # the wall-clock budget and risk a duplicate decision.
                    raise LLMError(
                        CODE_MODEL_ERROR,
                        "model request timed out",
                        {"model": self.config.model, "timeout_s": self.config.timeout_s},
                    ) from exc
                except httpx.HTTPError as exc:
                    raise LLMError(
                        CODE_MODEL_ERROR,
                        "model request failed",
                        {"model": self.config.model, "error": type(exc).__name__},
                    ) from exc

                status = response.status_code
                if status == 429:
                    message = _response_message(response)
                    retry_after_s = _retry_after_seconds(response, message)
                    statuses.append(status)
                    if _is_quota_message(message):
                        # A daily/free-tier quota will not clear in our retry
                        # window. Stop immediately and surface the cause.
                        raise LLMError(
                            CODE_MODEL_QUOTA,
                            "model quota exhausted; not retrying",
                            {
                                "status": 429,
                                "retry_after_s": retry_after_s,
                                "message": _redact(message, self.config.api_key),
                            },
                        )
                    if (
                        retry_after_s is not None
                        and retry_after_s > RATE_LIMIT_MAX_RETRY_AFTER_S
                    ):
                        raise LLMError(
                            CODE_MODEL_ERROR,
                            f"model rate limited for {retry_after_s}s; not retrying",
                            {
                                "status": 429,
                                "retry_after_s": retry_after_s,
                                "message": _redact(message, self.config.api_key),
                                "attempts": attempts,
                                "statuses": list(statuses),
                            },
                        )
                    allowed = min(
                        self.config.max_retries, MAX_RATE_LIMIT_RETRIES
                    )
                    if retries_used >= allowed:
                        raise LLMError(
                            CODE_MODEL_ERROR,
                            f"model returned HTTP 429 after {attempts} attempts",
                            {
                                "status": 429,
                                "attempts": attempts,
                                "statuses": list(statuses),
                            },
                        )
                    retries_used += 1
                    self._sleep(
                        self.config.retry_backoff_s * (2 ** (retries_used - 1))
                    )
                    continue

                if 500 <= status <= 599:
                    statuses.append(status)
                    if retries_used >= self.config.max_retries:
                        raise LLMError(
                            CODE_MODEL_ERROR,
                            f"model returned HTTP {status} after {attempts} attempts",
                            {
                                "status": status,
                                "attempts": attempts,
                                "statuses": list(statuses),
                            },
                        )
                    retries_used += 1
                    self._sleep(
                        self.config.retry_backoff_s * (2 ** (retries_used - 1))
                    )
                    continue

                break
        finally:
            if owned:
                client.close()

        try:
            body = response.json()
        except ValueError as exc:
            raise LLMError(
                CODE_MODEL_INVALID_RESPONSE,
                "model returned a non-JSON body",
                {"model": self.config.model, "status": response.status_code},
            ) from exc

        if response.status_code >= 400:
            message = ""
            if isinstance(body, Mapping):
                error = body.get("error")
                if isinstance(error, Mapping):
                    message = str(error.get("message") or "")
                elif error is not None:
                    message = str(error)
                if not message:
                    message = str(body.get("message") or "")
            raise LLMError(
                CODE_MODEL_ERROR,
                f"model returned HTTP {response.status_code}",
                {
                    "model": self.config.model,
                    "status": response.status_code,
                    "message": _redact(message, self.config.api_key)[:300],
                },
            )

        if not isinstance(body, Mapping):
            raise LLMError(
                CODE_MODEL_INVALID_RESPONSE,
                "model returned an unexpected body",
                {"model": self.config.model, "status": response.status_code},
            )

        return _extract_tool_call(
            body, model=self.config.model, secret=self.config.api_key
        )

    # --------------------------------------------------------------- lifecycle
    def close(self) -> None:
        if self._client is not None and self._owns_client:
            self._client.close()

    def __enter__(self) -> "LLMClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = [
    "CODE_MODEL_ERROR",
    "CODE_MODEL_INVALID_RESPONSE",
    "CODE_MODEL_INVALID_TOOL_CALL",
    "CODE_MODEL_MALFORMED_FUNCTION_CALL",
    "CODE_MODEL_MULTIPLE_TOOL_CALLS",
    "CODE_MODEL_NOT_CONFIGURED",
    "CODE_MODEL_NO_TOOL_CALL",
    "CODE_MODEL_QUOTA",
    "DEFAULT_MAX_OUTPUT_TOKENS",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_RETRY_BACKOFF_S",
    "DEFAULT_TIMEOUT_S",
    "LLMClient",
    "LLMError",
    "ModelConfig",
    "ToolCall",
]

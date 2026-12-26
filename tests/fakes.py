"""Scripted stand-in for groq.Groq, built from the SDK's own response types."""

from __future__ import annotations

import copy
import json
from typing import Any

import groq
import httpx
from groq.types.chat import ChatCompletion

_REQUEST = httpx.Request("POST", "https://api.groq.test/openai/v1/chat/completions")


def tool_call(call_id: str, name: str, arguments: str | dict[str, Any]) -> dict[str, Any]:
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}


def tool_calls_response(*calls: dict[str, Any], content: str | None = None) -> ChatCompletion:
    return _completion(
        {"role": "assistant", "content": content, "tool_calls": list(calls)}, "tool_calls"
    )


def text_response(text: str, finish_reason: str = "stop") -> ChatCompletion:
    return _completion({"role": "assistant", "content": text}, finish_reason)


def _completion(message: dict[str, Any], finish_reason: str) -> ChatCompletion:
    return ChatCompletion.model_validate(
        {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 0,
            "model": "llama-3.3-70b-versatile",
            "choices": [
                {"index": 0, "finish_reason": finish_reason, "logprobs": None, "message": message}
            ],
        }
    )


def status_error(
    status: int, *, headers: dict[str, str] | None = None, body: Any = None
) -> groq.APIStatusError:
    """Build the same exception subclass the SDK raises for a given HTTP status."""
    response = httpx.Response(status, headers=headers or {}, request=_REQUEST)
    cls = {
        400: groq.BadRequestError,
        401: groq.AuthenticationError,
        404: groq.NotFoundError,
        429: groq.RateLimitError,
    }.get(status, groq.InternalServerError if status >= 500 else groq.APIStatusError)
    return cls(f"HTTP {status}", response=response, body=body)


def connection_error() -> groq.APIConnectionError:
    return groq.APIConnectionError(request=_REQUEST)


class _Completions:
    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> ChatCompletion:
        self.calls.append(copy.deepcopy(kwargs))
        if not self._script:
            raise AssertionError("FakeClient script exhausted: unexpected extra API call.")
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class _Chat:
    def __init__(self, completions: _Completions) -> None:
        self.completions = completions


class FakeClient:
    """`client.chat.completions.create(**kw)` returns or raises the scripted items in order."""

    api_key: str | None = None

    def __init__(self, *script: Any) -> None:
        self.completions = _Completions(list(script))
        self.chat = _Chat(self.completions)

    @property
    def calls(self) -> list[dict[str, Any]]:
        return self.completions.calls

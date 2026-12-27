"""Adapters that let OpenAI and Anthropic clients stand in for a Groq client.

The loop speaks one format: Groq's chat completions. Each adapter wraps an SDK client you built,
translates that format where the provider differs, and turns its exceptions into ProviderError.
No SDK is imported here. See docs/decisions/08-provider-adapters.md.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, Protocol, TypedDict

from toolcall.errors import ProviderError
from toolcall.executor import parse_arguments, read_field


class ChatRequest(TypedDict):
    """What the loop sends to every adapter."""

    model: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    tool_choice: str
    parallel_tool_calls: bool
    temperature: float
    max_completion_tokens: int
    timeout: float


class ChatMessage(TypedDict):
    content: str | None
    tool_calls: list[dict[str, Any]]


class ChatChoice(TypedDict):
    finish_reason: str
    message: ChatMessage


class ChatResponse(TypedDict):
    """What the loop reads from a response. An SDK object with the same fields works too."""

    choices: list[ChatChoice]


class ProviderAdapter(Protocol):
    """A client for `run_conversation()`, which calls `chat.completions.create(**ChatRequest)`.

    `create` returns a ChatResponse, or raises ProviderError or a Groq SDK error.
    """

    chat: Any
    api_key: Any  # removed from traces


class _Adapter:
    def __init__(self, client: Any) -> None:
        self.api_key = getattr(client, "api_key", None)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self._client = client

    def _create(self, **request: Any) -> Any:
        raise NotImplementedError


class GroqAdapter(_Adapter):
    """Passes everything through. A plain Groq client works just as well."""

    def _create(self, **request: Any) -> Any:
        return self._client.chat.completions.create(**request)


class OpenAIAdapter(_Adapter):
    """For `openai.OpenAI(max_retries=0)`. Uses the Chat Completions API.

    The two options are sent only when set, because some models reject them. GPT-5.4 to 5.6 need
    `reasoning_effort="none"` to call tools here.
    """

    def __init__(
        self, client: Any, *, reasoning_effort: str | None = None, parallel_tool_calls: bool | None = None
    ) -> None:
        super().__init__(client)
        self._reasoning_effort = reasoning_effort
        self._parallel_tool_calls = parallel_tool_calls

    def _create(self, **request: Any) -> Any:
        kwargs = {key: request[key] for key in ("model", "messages", "max_completion_tokens", "timeout")}
        # Temperature is left out because reasoning models reject it.
        if self._reasoning_effort is not None:
            kwargs["reasoning_effort"] = self._reasoning_effort
        if request["tools"]:  # an empty list is rejected
            kwargs |= {key: request[key] for key in ("tools", "tool_choice")}
            if self._parallel_tool_calls is not None:
                kwargs["parallel_tool_calls"] = self._parallel_tool_calls
        response = _call(self._client.chat.completions.create, kwargs)

        choice = (read_field(response, "choices") or [None])[0]
        message = read_field(choice, "message")
        refusal = read_field(message, "refusal")
        if refusal:  # comes back as a success with no content
            raise ProviderError(f"The model declined to answer: {refusal}")
        if read_field(choice, "finish_reason") == "length":  # any tool call may be incomplete
            text = read_field(message, "content")
            return {"choices": [{"finish_reason": "length", "message": {"content": text, "tool_calls": []}}]}
        return response


class AnthropicAdapter(_Adapter):
    """For `anthropic.Anthropic(max_retries=0)`. Uses the Messages API."""

    def __init__(self, client: Any) -> None:
        super().__init__(client)
        # Assistant content by its tool call ids. The API wants it back unchanged, with thinking
        # blocks that the loop's format cannot hold.
        # shortcut: grows until the adapter is dropped, so make one per conversation in a
        # long-lived process.
        self._sent_by_model: dict[tuple[str, ...], Any] = {}

    def _create(self, **request: Any) -> ChatResponse:
        messages = request["messages"]
        kwargs: dict[str, Any] = {
            "model": request["model"],
            "max_tokens": request["max_completion_tokens"],
            "messages": self._to_messages(messages),
            # Without one, the SDK raises ValueError for a large max_tokens.
            "timeout": request["timeout"],
        }
        # Temperature is left out because Claude 4.7 and later reject any value but 1.
        system = "\n\n".join(m["content"] for m in messages if m["role"] in ("system", "developer"))
        if system:
            kwargs["system"] = system
        if request["tools"]:
            kwargs["tools"] = [
                {"name": f["name"], "description": f["description"], "input_schema": f["parameters"]}
                for f in (tool["function"] for tool in request["tools"])
            ]
            kwargs["tool_choice"] = {
                "type": request["tool_choice"],
                "disable_parallel_tool_use": not request["parallel_tool_calls"],
            }
        return self._to_response(_call(self._client.messages.create, kwargs))

    def _to_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        results: list[dict[str, Any]] | None = None  # the user message that collects tool results
        for m in messages:
            if m["role"] == "tool":
                if results is None:
                    results = []
                    out.append({"role": "user", "content": results})
                result = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                results.append(result | ({"is_error": True} if _is_error(m["content"]) else {}))
                continue
            results = None
            if m["role"] == "assistant" and m.get("tool_calls"):
                out.append({"role": "assistant", "content": self._assistant_content(m)})
            elif m["role"] == "user" or (m["role"] == "assistant" and m["content"]):  # empty is rejected
                out.append({"role": m["role"], "content": m["content"]})
        return out

    def _assistant_content(self, message: dict[str, Any]) -> Any:
        calls = message["tool_calls"]
        original = self._sent_by_model.get(tuple(call["id"] for call in calls))
        if original is not None:
            return original
        blocks: list[dict[str, Any]] = []
        if message.get("content"):
            blocks.append({"type": "text", "text": message["content"]})
        for call in calls:
            function = call["function"]
            blocks.append({
                "type": "tool_use", "id": call["id"], "name": function["name"],
                "input": parse_arguments(function["arguments"]),
            })
        return blocks

    def _to_response(self, response: Any) -> ChatResponse:
        stop_reason = read_field(response, "stop_reason")
        if stop_reason == "refusal":  # comes back as a success, often with no text
            raise ProviderError("The model declined to answer (stop_reason: refusal).")
        content = read_field(response, "content") or []
        text = "".join(read_field(b, "text") for b in content if read_field(b, "type") == "text")
        calls = []
        if stop_reason == "tool_use":  # after any other stop, a call may be incomplete
            calls = [
                {"id": read_field(b, "id"), "type": "function", "function": {
                    "name": read_field(b, "name"), "arguments": json.dumps(read_field(b, "input")),
                }}
                for b in content if read_field(b, "type") == "tool_use"
            ]
            self._sent_by_model[tuple(call["id"] for call in calls)] = content
        cut_off = stop_reason in ("max_tokens", "model_context_window_exceeded")
        finish_reason = "tool_calls" if calls else "length" if cut_off else "stop"
        return {"choices": [{"finish_reason": finish_reason, "message": {"content": text, "tool_calls": calls}}]}


def _is_error(content: str) -> bool:
    """True for the {"error": ...} content that `errors.error_content()` builds."""
    try:
        parsed = json.loads(content)
    except (ValueError, RecursionError):
        return False
    return isinstance(parsed, dict) and parsed.keys() == {"error"}


def _call(create: Callable[..., Any], kwargs: dict[str, Any]) -> Any:
    try:
        return create(**kwargs)
    except Exception as exc:
        # The openai and anthropic SDKs name their exception classes alike, so names are enough.
        names = {cls.__name__ for cls in type(exc).__mro__}
        if not names & {"APIError", "OpenAIError", "AnthropicError"}:
            raise  # a bug, not an API failure
        raise ProviderError(
            f"{type(exc).__name__}: {exc}", retryable=_is_retryable(exc, names),
            response=getattr(exc, "response", None),
        ) from exc


# Sent as a 429, but waiting does not help.
_OUT_OF_CREDIT = {"insufficient_quota", "enforced_spend_limit_reached"}


def _is_retryable(exc: Exception, names: set[str]) -> bool:
    if "APIConnectionError" in names:  # includes APITimeoutError
        return True
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    codes = {getattr(exc, "code", None), details.get("error_code") if isinstance(details, dict) else None}
    if headers.get("x-should-retry") == "false" or codes & _OUT_OF_CREDIT:
        return False
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and (status in (408, 409, 429) or status >= 500)

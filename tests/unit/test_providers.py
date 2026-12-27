"""Provider adapters, driven by offline fakes. See docs/decisions/08-provider-adapters.md."""

import copy
import json
from types import SimpleNamespace
from typing import Any

import pytest

from tests.fakes import (
    FakeClient,
    status_error,
    text_response,
    tool_call,
    tool_calls_response,
)
from toolcall import Settings, ToolError, ToolRegistry, run_conversation
from toolcall.providers import AnthropicAdapter, GroqAdapter, OpenAIAdapter
from toolcall.trace import record_conversation, replay


# Stand-ins with the class names and attributes of the openai and anthropic SDK exceptions.
class APIError(Exception):
    pass


class APIStatusError(APIError):
    def __init__(self, status: int, headers: dict[str, str] | None = None, body: Any = None, code: Any = None):
        super().__init__(f"HTTP {status}")
        self.status_code, self.body, self.code = status, body, code
        self.response = SimpleNamespace(headers=headers or {})


class APIConnectionError(APIError):
    pass


class APITimeoutError(APIConnectionError):
    pass


class FakeAnthropic:
    """`client.messages.create(**kw)` returns or raises the scripted items in order."""

    api_key = "sk-ant-" + "notarealkey" * 3

    def __init__(self, *script: Any) -> None:
        self.script, self.calls = list(script), []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs: Any) -> Any:
        self.calls.append(copy.deepcopy(kwargs))
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def message(stop_reason, *blocks):
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks))


def text(value):
    return SimpleNamespace(type="text", text=value)


def tool_use(call_id, **arguments):
    return SimpleNamespace(type="tool_use", id=call_id, name="double", input=arguments)


def thinking(signature):
    return SimpleNamespace(type="thinking", thinking="", signature=signature)


@pytest.fixture
def registry():
    tools = ToolRegistry()

    @tools.register
    def double(n: int) -> int:
        """Double a number.

        Args:
            n: The number.
        """
        if n < 0:
            raise ToolError("negative")
        return n * 2

    return tools


def converse(adapter, registry, prompt: Any = "hi", **options):
    sleeps: list[float] = []
    settings = options.pop("settings", Settings(model="some-model"))
    result = run_conversation(
        prompt, client=adapter, registry=registry, settings=settings, system_prompt="Be brief.",
        sleep=sleeps.append, rng=lambda: 1.0, **options,
    )
    return result, sleeps


# Groq


def test_groq_adapter_sends_and_returns_exactly_what_a_plain_client_does(registry):
    script = [tool_calls_response(tool_call("a", "double", {"n": 2})), text_response("4")]
    plain, wrapped = FakeClient(*script), FakeClient(*script)
    expected, _ = converse(plain, registry)
    actual, _ = converse(GroqAdapter(wrapped), registry)
    assert wrapped.calls == plain.calls
    assert (actual.status, actual.text, actual.messages) == (expected.status, expected.text, expected.messages)


def test_groq_adapter_keeps_groq_specific_retries(registry):
    bad_call = status_error(400, body={"error": {"code": "tool_use_failed"}})
    result, sleeps = converse(GroqAdapter(FakeClient(bad_call, text_response("ok"))), registry)
    assert (result.status, sleeps) == ("ok", [1])


# OpenAI


def test_openai_round_trip_uses_the_chat_completions_format(registry):
    client = FakeClient(
        tool_calls_response(tool_call("a", "double", {"n": 2}), tool_call("b", "double", {"n": -1})),
        text_response("done"),
    )
    result, _ = converse(OpenAIAdapter(client), registry)
    assert (result.status, result.text, result.max_parallel_calls) == ("ok", "done", 2)
    first, second = client.calls
    assert first["messages"][0] == {"role": "system", "content": "Be brief."}
    assert first["max_completion_tokens"] == 512
    assert first["tools"][0]["function"]["name"] == "double"
    assert [c["id"] for c in second["messages"][2]["tool_calls"]] == ["a", "b"]
    assert second["messages"][3:] == [
        {"role": "tool", "tool_call_id": "a", "content": "4"},
        {"role": "tool", "tool_call_id": "b", "content": '{"error": "negative"}'},
    ]


def test_openai_requests_leave_out_what_some_models_reject(registry):
    client = FakeClient(text_response("hello"), text_response("hello"))
    converse(OpenAIAdapter(client), ToolRegistry())
    converse(OpenAIAdapter(client), registry)
    always = {"model", "messages", "max_completion_tokens", "timeout"}
    assert [set(call) for call in client.calls] == [always, always | {"tools", "tool_choice"}]


@pytest.mark.parametrize("parallel", [True, False])
def test_openai_options_are_sent_only_when_set(registry, parallel):
    client = FakeClient(text_response("hello"), text_response("hello"))
    adapter = OpenAIAdapter(client, reasoning_effort="none", parallel_tool_calls=parallel)
    converse(adapter, registry)
    converse(adapter, ToolRegistry())
    with_tools, without_tools = client.calls
    assert (with_tools["reasoning_effort"], with_tools["parallel_tool_calls"]) == ("none", parallel)
    assert without_tools["reasoning_effort"] == "none"
    assert "parallel_tool_calls" not in without_tools  # rejected without tools


@pytest.mark.parametrize("arguments", ["", "{}", '{"n": '])
def test_openai_cut_off_tool_call_does_not_run(arguments):
    ran = []
    tools = ToolRegistry()

    @tools.register
    def ping(n: int = 1) -> str:
        """Ping."""
        ran.append(n)
        return "pong"

    cut_off = tool_calls_response(tool_call("a", "ping", arguments), content="Let me")
    cut_off.choices[0].finish_reason = "length"
    result, _ = converse(OpenAIAdapter(FakeClient(cut_off)), tools)
    assert (result.status, result.text, result.tool_calls, ran) == ("truncated", "Let me", [], [])


def test_openai_refusal_is_an_error_and_not_an_empty_answer(registry):
    refused = text_response("")
    refused.choices[0].message = refused.choices[0].message.model_copy(
        update={"content": None, "refusal": "I can't help."}
    )
    result, sleeps = converse(OpenAIAdapter(FakeClient(refused)), registry)
    assert (result.status, result.text, sleeps) == ("api_error", None, [])
    assert "I can't help." in (result.error or "")


def test_openai_cut_off_answer_is_truncated(registry):
    result, _ = converse(OpenAIAdapter(FakeClient(text_response("The answ", "length"))), registry)
    assert (result.status, result.text) == ("truncated", "The answ")


# Anthropic


def test_anthropic_request_puts_system_tools_and_limit_where_the_api_wants_them(registry):
    client = FakeAnthropic(message("end_turn", text("Hello"), text(" there")))
    result, _ = converse(AnthropicAdapter(client), registry)
    assert (result.status, result.text) == ("ok", "Hello there")
    [request] = client.calls
    assert request == {  # no temperature: current Claude models reject it
        "model": "some-model",
        "max_tokens": 512,
        "timeout": 60.0,
        "system": "Be brief.",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{
            "name": "double",
            "description": "Double a number.",
            "input_schema": {
                "type": "object",
                "properties": {"n": {"type": "integer", "description": "The number."}},
                "required": ["n"],
                "additionalProperties": False,
            },
        }],
        "tool_choice": {"type": "auto", "disable_parallel_tool_use": False},
    }


def test_anthropic_without_tools_sends_no_tool_fields():
    client = FakeAnthropic(message("end_turn", text("Hello")))
    converse(AnthropicAdapter(client), ToolRegistry())
    assert set(client.calls[0]) == {"model", "max_tokens", "timeout", "system", "messages"}


def test_anthropic_parallel_results_go_back_in_one_user_message_with_error_flags(registry):
    client = FakeAnthropic(
        message("tool_use", text("Working."), tool_use("a", n=2), tool_use("b", n=-1)),
        message("end_turn", text("done")),
    )
    result, _ = converse(AnthropicAdapter(client), registry)
    assert (result.status, result.text, result.max_parallel_calls) == ("ok", "done", 2)
    assert client.calls[1]["messages"][2:] == [{
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "a", "content": "4"},
            {"type": "tool_result", "tool_use_id": "b", "content": '{"error": "negative"}', "is_error": True},
        ],
    }]


def test_anthropic_assistant_turns_go_back_unchanged_including_thinking(registry):
    first = [thinking("sig-1"), tool_use("a", n=1)]
    second = [thinking("sig-2"), text("More."), tool_use("b", n=2)]
    client = FakeAnthropic(message("tool_use", *first), message("tool_use", *second), message("end_turn", text("x")))
    converse(AnthropicAdapter(client), registry)
    sent = client.calls[2]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user", "assistant", "user"]
    assert (sent[1]["content"], sent[3]["content"]) == (first, second)


def test_anthropic_accepts_a_history_it_did_not_produce(registry):
    history = [
        {"role": "system", "content": "One."},
        {"role": "user", "content": "double 2"},
        {"role": "assistant", "content": "Sure.", "tool_calls": [tool_call("a", "double", {"n": 2})]},
        {"role": "tool", "tool_call_id": "a", "content": "4"},
        {"role": "assistant", "content": ""},
        {"role": "user", "content": "and?"},
    ]
    client = FakeAnthropic(message("end_turn", text("4")))
    converse(AnthropicAdapter(client), registry, prompt=history)
    assert client.calls[0]["system"] == "One."
    assert client.calls[0]["messages"] == [  # the empty assistant message is dropped: the API rejects it
        {"role": "user", "content": "double 2"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "Sure."},
            {"type": "tool_use", "id": "a", "name": "double", "input": {"n": 2}},
        ]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "4"}]},
        {"role": "user", "content": "and?"},
    ]


def test_anthropic_developer_messages_become_part_of_the_system_prompt(registry):
    history = [
        {"role": "system", "content": "One."},
        {"role": "developer", "content": "Two."},
        {"role": "user", "content": "hi"},
    ]
    client = FakeAnthropic(message("end_turn", text("x")))
    converse(AnthropicAdapter(client), registry, prompt=history)
    assert client.calls[0]["system"] == "One.\n\nTwo."
    assert client.calls[0]["messages"] == [{"role": "user", "content": "hi"}]


@pytest.mark.parametrize("arguments", ["", None])
def test_anthropic_accepts_a_history_with_empty_tool_arguments(registry, arguments):
    call = {"id": "a", "type": "function", "function": {"name": "double", "arguments": arguments}}
    history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "a", "content": "4"},
    ]
    client = FakeAnthropic(message("end_turn", text("x")))
    result, _ = converse(AnthropicAdapter(client), registry, prompt=history)
    assert result.status == "ok"
    assert client.calls[0]["messages"][1]["content"][0]["input"] == {}


@pytest.mark.parametrize("stop_reason", ["max_tokens", "model_context_window_exceeded"])
def test_anthropic_cut_off_response_is_truncated_and_runs_no_tool(registry, stop_reason):
    client = FakeAnthropic(message(stop_reason, text("Let me"), tool_use("a", n=2)))
    result, _ = converse(AnthropicAdapter(client), registry)
    assert (result.status, result.text, result.tool_calls) == ("truncated", "Let me", [])


def test_anthropic_refusal_is_an_error_and_not_an_empty_answer(registry):
    client = FakeAnthropic(message("refusal"))
    result, sleeps = converse(AnthropicAdapter(client), registry)
    assert (result.status, result.text, sleeps) == ("api_error", None, [])
    assert "refusal" in (result.error or "")


# The same for both


@pytest.mark.parametrize("with_tools", [True, False])
def test_temperature_is_never_sent_and_the_request_timeout_always_is(registry, with_tools):
    tools = registry if with_tools else ToolRegistry()
    settings = Settings(model="some-model", temperature=0.7, request_timeout_s=7)
    openai_client = FakeClient(text_response("ok"))
    anthropic_client = FakeAnthropic(message("end_turn", text("ok")))
    converse(OpenAIAdapter(openai_client), tools, settings=settings)
    converse(AnthropicAdapter(anthropic_client), tools, settings=settings)
    for [request] in (openai_client.calls, anthropic_client.calls):
        assert "temperature" not in request
        assert ("tools" in request) is with_tools
        assert request["timeout"] == 7


def openai(*script):
    return OpenAIAdapter(FakeClient(*script, text_response("ok")))


def anthropic(*script):
    return AnthropicAdapter(FakeAnthropic(*script, message("end_turn", text("ok"))))


SPEND_CAP = {"error": {"type": "rate_limit_error", "details": {"error_code": "enforced_spend_limit_reached"}}}


@pytest.mark.parametrize("make", [openai, anthropic])
@pytest.mark.parametrize("error, retried", [
    (APIConnectionError("down"), True),
    (APITimeoutError("slow"), True),
    (APIStatusError(408), True),
    (APIStatusError(409), True),
    (APIStatusError(429), True),
    (APIStatusError(500), True),
    (APIStatusError(529), True),
    (APIStatusError(400), False),
    (APIStatusError(401), False),
    (APIStatusError(500, {"x-should-retry": "false"}), False),
    (APIStatusError(429, code="insufficient_quota"), False),
    (APIStatusError(429, body=SPEND_CAP), False),
    (APIError("unknown"), False),
], ids=lambda value: f"{type(value).__name__}-{getattr(value, 'status_code', value)}")
def test_only_temporary_provider_errors_are_retried(registry, make, error, retried):
    result, sleeps = converse(make(error), registry)
    assert (result.status, sleeps) == (("ok", [1]) if retried else ("api_error", []))
    if not retried:
        assert f"{type(error).__name__}: {error}" in (result.error or "")


@pytest.mark.parametrize("make", [openai, anthropic])
def test_retry_after_is_honoured_and_a_long_wait_gives_up(registry, make):
    result, sleeps = converse(make(APIStatusError(429, {"retry-after": "7"})), registry)
    assert (result.status, sleeps) == ("ok", [7])
    result, sleeps = converse(make(APIStatusError(429, {"retry-after": "900"})), registry)
    assert (result.status, sleeps) == ("api_error", [])


@pytest.mark.parametrize("make", [openai, anthropic])
def test_a_bug_in_the_caller_is_not_hidden_as_an_api_error(registry, make):
    with pytest.raises(TypeError, match="unexpected keyword"):
        converse(make(TypeError("unexpected keyword")), registry)


# Traces


def test_an_anthropic_conversation_can_be_recorded_and_replayed(registry):
    client = FakeAnthropic(
        message("tool_use", tool_use("a", n=2)), message("end_turn", text(f"4 {FakeAnthropic.api_key}"))
    )
    _, trace = record_conversation("hi", client=AnthropicAdapter(client), registry=registry)
    assert client.api_key not in json.dumps(trace.model_dump())
    assert trace.turns[0].outcomes[0].content == "4"
    assert replay(trace, registry).ok

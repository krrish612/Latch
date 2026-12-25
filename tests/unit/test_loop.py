"""The conversation loop, driven by a scripted client."""

import json

import pytest

from tests.fakes import FakeClient, text_response, tool_call, tool_calls_response
from toolcall import Settings, run_conversation
from toolcall.tools import default_registry


def converse(*script, prompt="hi", **settings):
    client = FakeClient(*script)
    sleeps = []
    result = run_conversation(
        prompt, client=client, registry=default_registry(), settings=Settings(**settings),
        sleep=sleeps.append, rng=lambda: 1.0,
    )
    return result, client, sleeps


def test_plain_answer_uses_one_turn_and_no_tools():
    result, client, _ = converse(text_response("Hello"))
    assert (result.status, result.text, result.turns, result.tool_calls) == ("ok", "Hello", 1, [])
    request = client.calls[0]
    assert request["model"] == Settings().model
    assert request["parallel_tool_calls"] is True
    assert len(request["tools"]) == 5
    assert [m["role"] for m in request["messages"]] == ["system", "user"]


def test_parallel_results_are_sent_back_in_order_with_their_ids():
    result, client, _ = converse(
        tool_calls_response(
            tool_call("id_p", "get_weather", {"city": "Paris"}),
            tool_call("id_t", "get_weather", {"city": "Tokyo"}),
        ),
        text_response("done"),
    )
    assert (result.status, result.turns, result.max_parallel_calls) == ("ok", 2, 2)
    assistant, first, second = client.calls[1]["messages"][2:]
    assert [c["id"] for c in assistant["tool_calls"]] == ["id_p", "id_t"]
    assert [(m["role"], m["tool_call_id"]) for m in (first, second)] == [("tool", "id_p"), ("tool", "id_t")]
    assert [json.loads(m["content"])["city"] for m in (first, second)] == ["Paris", "Tokyo"]


def test_chained_calls_take_one_turn_each():
    result, _, _ = converse(
        tool_calls_response(tool_call("1", "calculator", {"expression": "12*12"})),
        tool_calls_response(tool_call("2", "square_root", {"x": 144})),
        text_response("12"),
    )
    assert (result.status, result.turns) == ("ok", 3)
    assert result.tool_calls == ["calculator", "square_root"]


def test_missing_call_id_still_pairs_the_call_with_its_reply():
    _, client, _ = converse(
        tool_calls_response(tool_call("", "square_root", {"x": 4})), text_response("2")
    )
    assistant, reply = client.calls[1]["messages"][2:]
    assert reply["tool_call_id"]
    assert assistant["tool_calls"][0]["id"] == reply["tool_call_id"]


def test_message_list_prompt_is_used_as_is_and_not_mutated():
    prompt = [{"role": "user", "content": "hi"}]
    _, client, _ = converse(text_response("yo"), prompt=prompt)
    assert client.calls[0]["messages"] == prompt
    assert len(prompt) == 1


@pytest.mark.parametrize(
    "raw", ["{broken", "[1]", "", '{"x": NaN}', '{"x":' + "[" * 200_000],
    ids=["broken", "list", "empty", "nan", "deep"],
)
def test_bad_arguments_are_reported_and_echoed_as_valid_json(raw):
    result, client, _ = converse(
        tool_calls_response(tool_call("c1", "square_root", raw)), text_response("Sorry")
    )
    assert (result.status, result.had_tool_error) == ("ok", True)
    assistant, reply = client.calls[1]["messages"][2:]
    assert assistant["tool_calls"][0]["function"]["arguments"] == "{}"
    assert "error" in json.loads(reply["content"])

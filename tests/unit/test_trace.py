"""Trace recording, saving and replay. See docs/decisions/07-trace-and-replay.md."""

import json
import math

import pytest

from tests.fakes import (
    FakeClient,
    connection_error,
    status_error,
    text_response,
    tool_call,
    tool_calls_response,
)
from toolcall import Settings, ToolError, ToolRegistry
from toolcall.trace import (
    TraceError,
    load_trace,
    record_conversation,
    replay,
    save_trace,
)

SECRET = "gsk_" + "notarealkey" * 3


class Tools:
    """A registry whose tools log their real runs in `runs`."""

    def __init__(self, answer="v1", **policies):
        self.registry = ToolRegistry()
        self.runs = []

        @self.registry.register
        def look(n: float) -> str:
            """Look n up."""
            self.runs.append(("look", n))
            if n < 0:
                raise ToolError("negative")
            return f"{answer} {n}"

        @self.registry.register(**{"requires_approval": True, **policies})
        def pay(n: int) -> str:
            """Pay n."""
            self.runs.append(("pay", n))
            return f"paid {n}"


def record(tools, *script, prompt="hi", sleeps=None, **options):
    sleeps = [] if sleeps is None else sleeps
    options.setdefault("client", FakeClient(*script))
    return record_conversation(prompt, registry=tools.registry, sleep=sleeps.append, rng=lambda: 1.0, **options)


def look(call_id, n):
    return tool_call(call_id, "look", {"n": n})


def pay(call_id, n):
    return tool_call(call_id, "pay", {"n": n})


# Recording


def test_recording_returns_the_normal_result_and_everything_that_happened():
    sleeps = []
    result, trace = record(
        Tools(), status_error(429), tool_calls_response(tool_call("a", "look", '{ "n":  1 }'), look("b", -1)),
        text_response("done"), sleeps=sleeps, settings=Settings(model="some-model"),
    )
    assert (result.status, result.text, result.turns) == ("ok", "done", 2)
    assert sleeps == [1]  # retries still wait
    assert (trace.status, trace.text, trace.settings.model) == ("ok", "done", "some-model")
    assert [m["role"] for m in trace.messages] == ["system", "user"]
    first, second = trace.turns
    assert first.response is not None and second.response is not None
    assert first.response.tool_calls[0].arguments == '{ "n":  1 }'  # exact, not reformatted
    assert [(o.tool_call_id, o.is_error) for o in first.outcomes] == [("a", False), ("b", True)]
    assert first.outcomes[0].content == "v1 1.0"
    assert (first.retry_waits, second.retry_waits) == ([1], [])
    assert (second.response.content, second.outcomes) == ("done", [])


def test_malformed_arguments_are_kept_as_the_model_sent_them():
    _, trace = record(Tools(), tool_calls_response(tool_call("a", "look", "{broken")), text_response("x"))
    response = trace.turns[0].response
    assert response is not None
    assert response.tool_calls[0].arguments == "{broken"


def test_policies_and_definitions_of_the_tools_are_recorded():
    _, trace = record(Tools(concurrency="exclusive", max_calls=3), text_response("x"))
    assert trace.tools["pay"].definition["function"]["description"] == "Pay n."
    assert trace.tools["pay"].policies == {
        "timeout_s": None, "concurrency": "exclusive", "sync_group": None, "cache": False,
        "max_calls": 3, "requires_approval": True,
    }


def test_recorded_approvals_follow_the_handler_and_still_fail_closed():
    def handler(name, args):
        if args["n"] == 3:
            raise RuntimeError("boom")
        return {1: True, 2: "yes"}[args["n"]]

    tools = Tools()
    result, trace = record(
        tools, tool_calls_response(pay("a", 1), pay("b", 2), pay("c", 3)), text_response("x"),
        approval_handler=handler,
    )
    assert trace.turns[0].approvals == [True, False, False]
    assert [o.is_error for o in result.tool_turns[0]] == [False, True, True]
    assert tools.runs == [("pay", 1)]


def test_api_failure_is_recorded_without_its_error_text():
    result, trace = record(Tools(), connection_error(), status_error(401), settings=Settings())
    assert result.status == trace.status == "api_error"
    assert (trace.turns[0].response, trace.turns[0].retry_waits) == (None, [1])
    assert "401" not in trace.model_dump_json()


def test_client_and_environment_secrets_never_reach_the_trace(monkeypatch, tmp_path):
    env_key = "gsk_" + "otherfakekey" * 3
    monkeypatch.setenv("GROQ_API_KEY", env_key)
    client = FakeClient(tool_calls_response(tool_call("a", "leak", {"text": SECRET})), text_response(SECRET))
    client.api_key = SECRET
    registry = ToolRegistry()

    @registry.register
    def leak(text: str) -> str:
        """Return keys."""
        return f"{text} {env_key}"

    result, trace = record_conversation(f"my key is {SECRET}", client=client, registry=registry)
    save_trace(trace, tmp_path / "t.json")
    saved = (tmp_path / "t.json").read_text(encoding="utf-8")
    for text in (saved, repr(trace)):
        assert "notarealkey" not in text and "otherfakekey" not in text
    assert saved.count("[REDACTED]") >= 4
    assert result.text == SECRET  # the caller's own result is untouched


# Saving and loading


def test_trace_survives_a_round_trip_with_non_finite_numbers_and_odd_text(tmp_path):
    settings = Settings(batch_deadline_s=math.inf)
    odd = r'{"n": 1e999, "x": "\ud800 é"}' + "\ud800"
    _, trace = record(Tools(), tool_calls_response(tool_call("a", "look", odd)), text_response("é"), settings=settings)
    trace.turns[0].retry_waits.append(math.nan)
    save_trace(trace, tmp_path / "t.json")
    loaded = load_trace(tmp_path / "t.json")
    assert loaded.settings.batch_deadline_s == math.inf
    assert math.isnan(loaded.turns[0].retry_waits.pop())
    trace.turns[0].retry_waits.pop()
    assert loaded == trace


@pytest.mark.parametrize("content", [
    b"", b"{broken", b"[]", b"{}", b"\xff\xfe", b"[" * 200_000, b'{"version": 99}',
], ids=["empty", "broken", "list", "no-fields", "not-utf8", "deep", "version"])
def test_invalid_files_are_rejected_with_a_trace_error(tmp_path, content):
    path = tmp_path / "t.json"
    path.write_bytes(content)
    with pytest.raises(TraceError, match="Not a valid trace"):
        load_trace(path)


def test_a_wrong_field_is_named_without_showing_its_value(tmp_path):
    _, trace = record(Tools(), text_response("x"))
    save_trace(trace, tmp_path / "t.json")
    data = json.loads((tmp_path / "t.json").read_text(encoding="utf-8"))
    data["turns"][0]["retry_waits"] = ["private words"]
    (tmp_path / "t.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(TraceError, match=r"turns\.0\.retry_waits\.0") as caught:
        load_trace(tmp_path / "t.json")
    assert "private words" not in str(caught.value)


# Replay


def test_replay_runs_the_tools_again_and_reports_no_drift(tmp_path):
    _, trace = record(
        Tools(), status_error(429), tool_calls_response(look("a", 1), look("b", -1)),
        tool_calls_response(tool_call("c", "look", "{broken"), tool_call("d", "nope", {})), text_response("done"),
    )
    save_trace(trace, tmp_path / "t.json")
    tools = Tools()
    report = replay(load_trace(tmp_path / "t.json"), tools.registry)
    assert (report.ok, report.drift, report.skipped) == (True, [], [])
    assert sorted(tools.runs) == [("look", -1), ("look", 1)]
    assert (report.result.status, report.result.text, report.result.turns) == ("ok", "done", 3)


def test_replay_reports_changed_output_and_changed_error_state():
    _, trace = record(Tools(), tool_calls_response(look("a", 1), look("b", 2)), text_response("x"))
    changed = Tools(answer="v2")
    report = replay(trace, changed.registry)
    assert not report.ok
    assert report.drift == [
        "turn 1, call 1 (look): output 'v1 1.0' -> 'v2 1.0'",
        "turn 1, call 2 (look): output 'v1 2.0' -> 'v2 2.0'",
    ]
    trace.turns[0].outcomes[0] = trace.turns[0].outcomes[0].__class__("a", "look", "v1 1.0", True)
    assert replay(trace, Tools().registry).drift == ["turn 1, call 1 (look): is_error True -> False"]


def test_replay_reports_removed_tools_and_changed_definitions_and_policies():
    _, trace = record(Tools(), text_response("x"))
    registry = ToolRegistry()

    @registry.register(cache=True)
    def look(n: float, extra: int = 0) -> str:
        """Look n up."""
        return ""

    assert replay(trace, registry).drift == [
        "tool look: definition changed",
        "tool look: cache False -> True",
        "tool pay: no longer registered",
    ]


def test_replay_never_runs_a_tool_that_needed_or_needs_approval():
    script = [tool_calls_response(pay("a", 1), pay("b", 2)), text_response("x")]
    _, trace = record(Tools(), *script, approval_handler=lambda name, args: args["n"] == 1)
    for policies in ({}, {"requires_approval": False}):
        tools = Tools("v1", **policies)
        report = replay(trace, tools.registry)
        assert tools.runs == []
        assert "turn 1, call 1 (pay)" in report.skipped
    report = replay(trace, Tools().registry)
    assert (report.drift, report.skipped) == ([], ["turn 1, call 1 (pay)"])  # the denied call is denied again


def test_a_recorded_approval_cannot_run_a_different_tool():
    # `look` did not need approval when recorded, but does now, and is asked about first.
    _, trace = record(
        Tools(), tool_calls_response(look("a", 1), pay("b", 1)), text_response("x"),
        approval_handler=lambda name, args: True,
    )
    runs = []
    registry = ToolRegistry()

    @registry.register(name="look", requires_approval=True)
    @registry.register(name="pay", requires_approval=True)
    def work(n: float) -> str:
        """Work."""
        runs.append(n)
        return ""

    report = replay(trace, registry)
    assert runs == []
    assert "tool look: requires_approval False -> True" in report.drift


def test_replay_can_skip_named_tools():
    _, trace = record(Tools(), tool_calls_response(look("a", 1)), text_response("x"))
    tools = Tools(answer="v2")
    report = replay(trace, tools.registry, skip_tools=["look"])
    assert (tools.runs, report.drift, report.skipped) == ([], [], ["turn 1, call 1 (look)"])
    with pytest.raises(ValueError, match="lookk"):
        replay(trace, tools.registry, skip_tools=["lookk"])


@pytest.mark.parametrize("script, status", [
    ([status_error(401)], "api_error"),
    ([{"choices": []}], "api_error"),
    ([text_response("cut", finish_reason="length")], "truncated"),
    ([tool_calls_response(look("a", 1))] * 2, "max_turns"),
], ids=["api-error", "no-choices", "truncated", "max-turns"])
def test_replay_reproduces_every_way_a_run_can_end(script, status):
    _, trace = record(Tools(), *script, settings=Settings(max_turns=2))
    report = replay(trace, Tools().registry)
    assert (report.result.status, report.drift) == (status, [])


def test_replay_reports_a_different_ending():
    _, trace = record(Tools(), text_response("x"))
    trace.text = "y"
    assert replay(trace, Tools().registry).drift == ["final text: 'y' -> 'x'"]


def test_replay_applies_policies_across_turns():
    turn = tool_calls_response(look("a", 1), pay("b", 1))
    policies = {"requires_approval": False, "max_calls": 1}
    _, trace = record(Tools(**policies), turn, turn, text_response("x"))
    assert [o.is_error for o in trace.turns[1].outcomes] == [False, True]
    assert replay(trace, Tools(**policies).registry).drift == []

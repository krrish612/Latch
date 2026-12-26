"""Per-tool execution policies. See docs/decisions/06-execution-policies.md."""

import json
import threading
import time
from typing import Any

import pytest

from tests.fakes import FakeClient, text_response, tool_call, tool_calls_response
from toolcall import (
    RunState,
    ToolError,
    ToolRegistry,
    execute_tool_calls,
    run_conversation,
)


def noop() -> str:
    """Do nothing."""
    return "ok"


def test_policies_default_to_the_old_parallel_behaviour():
    registry = ToolRegistry()
    registry.register(noop)
    spec = registry.get("noop")
    assert spec is not None
    assert (spec.concurrency, spec.sync_group, spec.cache, spec.max_calls, spec.requires_approval) == (
        "parallel", None, False, None, False,
    )


def test_register_stores_policies_and_keeps_them_out_of_the_schema():
    registry = ToolRegistry()
    registry.register(name="plain")(noop)
    registry.register(
        name="strict", concurrency="exclusive", sync_group="db", cache=True, max_calls=2, requires_approval=True
    )(noop)
    spec = registry.get("strict")
    assert spec is not None
    assert (spec.concurrency, spec.sync_group, spec.cache, spec.max_calls, spec.requires_approval) == (
        "exclusive", "db", True, 2, True,
    )
    plain, strict = (s["function"] for s in registry.schemas())
    assert {**strict, "name": "plain"} == plain


@pytest.mark.parametrize("options", [{"concurrency": "exclusve"}, {"max_calls": 0}, {"max_calls": -1}])
def test_register_rejects_invalid_policies(options):
    with pytest.raises(ValueError, match=next(iter(options))):
        ToolRegistry().register(**options)(noop)


class Recorder:
    """Builds tools that log their start and end, so tests can check for overlap."""

    def __init__(self):
        self.registry = ToolRegistry()
        self.events = []

    def add(self, name, **policies):
        @self.registry.register(name=name, **policies)
        def work(n: int = 0, delay: float = 0.05) -> str:
            """Do some work."""
            self.events.append(("start", name, n))
            time.sleep(delay)
            self.events.append(("end", name, n))
            return f"{name}{n}"

    def ran_alone(self, name, n):
        """True if nothing else started or ended between this call's start and end."""
        start = self.events.index(("start", name, n))
        return self.events[start + 1] == ("end", name, n)


@pytest.fixture
def recorder():
    return Recorder()


def errors(outcomes):
    return [json.loads(o.content)["error"] if o.is_error else None for o in outcomes]


def test_exclusive_waits_for_earlier_calls_and_blocks_later_ones(recorder):
    recorder.add("read")
    recorder.add("write", concurrency="exclusive")
    calls = [
        tool_call("a", "read", {"n": 1}),
        tool_call("b", "read", {"n": 2, "delay": 0.15}),
        tool_call("c", "write", {"n": 3}),
        tool_call("d", "read", {"n": 4}),
        tool_call("e", "write", {"n": 5}),
    ]
    outcomes = execute_tool_calls(calls, recorder.registry)
    assert [(o.tool_call_id, o.content) for o in outcomes] == [
        ("a", "read1"), ("b", "read2"), ("c", "write3"), ("d", "read4"), ("e", "write5"),
    ]
    assert recorder.ran_alone("write", 3) and recorder.ran_alone("write", 5)
    starts = [n for kind, _, n in recorder.events if kind == "start"]
    assert sorted(starts[:2]) == [1, 2] and starts[2:] == [3, 4, 5]


def test_same_sync_group_runs_in_call_order_without_overlap(recorder):
    recorder.add("debit", sync_group="ledger")
    recorder.add("credit", sync_group="ledger")
    calls = [
        tool_call("a", "debit", {"n": 1, "delay": 0.1}),
        tool_call("b", "credit", {"n": 2}),
        tool_call("c", "debit", {"n": 3}),
    ]
    outcomes = execute_tool_calls(calls, recorder.registry)
    assert [(o.tool_call_id, o.content) for o in outcomes] == [("a", "debit1"), ("b", "credit2"), ("c", "debit3")]
    assert [(kind, n) for kind, _, n in recorder.events] == [
        ("start", 1), ("end", 1), ("start", 2), ("end", 2), ("start", 3), ("end", 3),
    ]


def test_a_sync_group_does_not_hold_up_other_groups_or_ungrouped_tools():
    registry = ToolRegistry()
    barrier = threading.Barrier(3)

    def meet() -> str:
        """Return once three calls are running at the same time."""
        barrier.wait(timeout=5)
        return "met"

    registry.register(name="one", sync_group="g1")(meet)
    registry.register(name="two", sync_group="g2")(meet)
    registry.register(name="free")(meet)
    calls = [tool_call(n, n, {}) for n in ("one", "two", "free")]
    assert [o.content for o in execute_tool_calls(calls, registry, default_timeout_s=6)] == ["met"] * 3


def test_time_spent_waiting_for_a_turn_does_not_count_towards_the_tool_timeout(recorder):
    recorder.add("write", concurrency="exclusive", timeout_s=0.5)
    calls = [tool_call(str(n), "write", {"n": n, "delay": 0.3}) for n in range(3)]
    assert errors(execute_tool_calls(calls, recorder.registry)) == [None, None, None]


def test_an_exclusive_call_never_starts_beside_a_timed_out_thread(recorder):
    # The timed-out thread is still running, so starting the write would overlap with it.
    recorder.add("read", timeout_s=0.1)
    recorder.add("write", concurrency="exclusive")
    calls = [tool_call("a", "read", {"n": 1, "delay": 0.4}), tool_call("b", "write", {"n": 2})]
    timed_out, wrote = execute_tool_calls(calls, recorder.registry)
    assert "timed out after 0.1s" in timed_out.content
    assert wrote.content == "write2"
    assert recorder.events.index(("end", "read", 1)) < recorder.events.index(("start", "write", 2))


def test_a_call_still_waiting_at_the_batch_deadline_is_reported_and_never_runs(recorder):
    recorder.add("write", concurrency="exclusive")
    calls = [tool_call("a", "write", {"n": 1, "delay": 0.5}), tool_call("b", "write", {"n": 2})]
    first, second = errors(execute_tool_calls(calls, recorder.registry, batch_deadline_s=0.2))
    assert first == "write timed out after batch deadline of 0.2s."
    assert second == "write was not started: earlier calls used up the batch deadline of 0.2s."
    time.sleep(0.5)
    assert ("start", "write", 2) not in recorder.events


def test_run_state_keeps_exclusive_calls_apart_across_turns(recorder):
    recorder.add("read", timeout_s=0.1)
    recorder.add("write", concurrency="exclusive")
    state = RunState()
    execute_tool_calls([tool_call("a", "read", {"n": 1, "delay": 0.4})], recorder.registry, state=state)
    execute_tool_calls([tool_call("b", "write", {"n": 2})], recorder.registry, state=state)
    assert recorder.events.index(("end", "read", 1)) < recorder.events.index(("start", "write", 2))


@pytest.fixture
def counted():
    """`add(name, **policies)` registers a tool; `runs` lists the arguments it really ran with."""

    class Counted:
        def __init__(self):
            self.registry = ToolRegistry()
            self.runs = []

        def add(self, name, **policies):
            @self.registry.register(name=name, **policies)
            def work(n: int, options: dict[str, int] | None = None, scale: float = 1) -> str:
                """Do some work."""
                self.runs.append((name, n))
                if n < 0:
                    raise ToolError("negative")
                return f"{name}{n} run {len(self.runs)}"

    return Counted()


def test_cache_runs_identical_calls_in_one_turn_once(counted):
    counted.add("look", cache=True)
    calls = [
        tool_call("a", "look", '{"n": 1, "options": {"x": 1, "y": 2}}'),
        tool_call("b", "look", '{"scale": 1.0, "options": {"y": 2, "x": 1}, "n": 1}'),
        tool_call("c", "look", {"n": 2}),
    ]
    outcomes = execute_tool_calls(calls, counted.registry)
    assert sorted(counted.runs) == [("look", 1), ("look", 2)]
    assert [o.tool_call_id for o in outcomes] == ["a", "b", "c"]
    assert outcomes[0].content == outcomes[1].content != outcomes[2].content


def test_cache_lasts_for_the_run_and_no_longer(counted):
    counted.add("look", cache=True)
    state = RunState()
    for _ in range(2):
        execute_tool_calls([tool_call("a", "look", {"n": 1})], counted.registry, state=state)
    assert len(counted.runs) == 1
    execute_tool_calls([tool_call("a", "look", {"n": 1})], counted.registry, state=RunState())
    assert len(counted.runs) == 2


def test_cache_is_kept_per_tool(counted):
    counted.add("one", cache=True)
    counted.add("two", cache=True)
    execute_tool_calls([tool_call(n, n, {"n": 1}) for n in ("one", "two")], counted.registry)
    assert sorted(counted.runs) == [("one", 1), ("two", 1)]


def test_errors_are_not_cached(counted):
    counted.add("look", cache=True)
    outcomes = execute_tool_calls([tool_call(i, "look", {"n": -1}) for i in "ab"], counted.registry)
    assert errors(outcomes) == ["negative", "negative"]
    assert len(counted.runs) == 2


def test_tools_without_cache_run_every_time(counted):
    counted.add("look")
    execute_tool_calls([tool_call(i, "look", {"n": 1}) for i in "ab"], counted.registry)
    assert len(counted.runs) == 2


def test_max_calls_caps_a_tool_across_the_run(counted):
    counted.add("search", max_calls=2)
    counted.add("other")
    state = RunState()
    calls = [tool_call(str(n), "search", {"n": n}) for n in range(3)] + [tool_call("o", "other", {"n": 9})]
    first = execute_tool_calls(calls, counted.registry, state=state)
    [second] = execute_tool_calls([tool_call("s", "search", {"n": 5})], counted.registry, state=state)
    limit = "search has reached its limit of 2 calls for this conversation. Do not call it again; use the results you already have."
    assert errors(first) == [None, None, limit, None]
    assert errors([second]) == [limit]
    assert sorted(counted.runs) == [("other", 9), ("search", 0), ("search", 1)]


def test_max_calls_counts_failed_runs_but_not_invalid_or_cached_calls(counted):
    counted.add("look", max_calls=2, cache=True)
    state = RunState()

    def call(arguments):
        return execute_tool_calls([tool_call("a", "look", arguments)], counted.registry, state=state)[0]

    assert "Invalid arguments" in call({"n": "x"}).content
    assert not call({"n": 1}).is_error
    assert not call({"n": 1}).is_error  # cached: does not use up a call
    assert errors([call({"n": -1})]) == ["negative"]
    assert "limit of 2 calls" in call({"n": 2}).content
    assert not call({"n": 1}).is_error  # still served from the cache


def test_max_calls_is_atomic_when_threads_share_a_run_state(counted):
    counted.add("search", max_calls=5)
    state = RunState()
    gate = threading.Barrier(8)
    outcomes = []

    def turn(i):
        gate.wait(timeout=5)
        calls = [tool_call(f"{i}-{n}", "search", {"n": n}) for n in range(4)]
        outcomes.extend(execute_tool_calls(calls, counted.registry, state=state))

    threads = [threading.Thread(target=turn, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(outcomes) == 32
    assert len(counted.runs) == sum(not o.is_error for o in outcomes) == 5


DENIED = "pay needs approval and was not approved, so it did not run. Do not retry it; tell the user."


def test_approval_fails_closed_without_a_handler(counted):
    counted.add("pay", requires_approval=True)
    counted.add("look")
    outcomes = execute_tool_calls([tool_call(n, n, {"n": 1}) for n in ("pay", "look")], counted.registry)
    assert errors(outcomes) == [DENIED, None]
    assert counted.runs == [("look", 1)]


def _raise(name, args):
    raise RuntimeError("secret detail")


@pytest.mark.parametrize("handler", [lambda n, a: False, lambda n, a: None, lambda n, a: "no", _raise])
def test_anything_but_true_from_the_handler_denies_the_call(counted, handler):
    counted.add("pay", requires_approval=True)
    outcomes = execute_tool_calls([tool_call("a", "pay", {"n": 1})], counted.registry, approval_handler=handler)
    assert errors(outcomes) == [DENIED]
    assert counted.runs == []


def test_handler_sees_validated_arguments_and_only_for_tools_that_need_it(counted):
    counted.add("pay", requires_approval=True)
    counted.add("look")
    asked = []

    def approve(name, args):
        asked.append((name, dict(args)))
        args["n"] = 999  # must not change what runs
        return True

    calls = [
        tool_call("a", "pay", {"n": 1}),
        tool_call("b", "pay", {"n": "bad"}),
        tool_call("c", "look", {"n": 2}),
    ]
    outcomes = execute_tool_calls(calls, counted.registry, approval_handler=approve)
    assert [o.is_error for o in outcomes] == [False, True, False]
    assert asked == [("pay", {"n": 1, "options": None, "scale": 1})]
    assert sorted(counted.runs) == [("look", 2), ("pay", 1)]


def test_a_slow_approval_does_not_use_up_the_batch_deadline(counted):
    counted.add("pay", requires_approval=True)

    def slow(name, args):
        time.sleep(0.3)
        return True

    [outcome] = execute_tool_calls(
        [tool_call("a", "pay", {"n": 1})], counted.registry, approval_handler=slow, batch_deadline_s=0.2
    )
    assert not outcome.is_error


def test_no_approval_is_asked_for_a_tool_that_reached_its_limit(counted):
    counted.add("pay", requires_approval=True, max_calls=1)
    asked = []
    outcomes = []
    state = RunState()
    for n in range(2):
        outcomes = execute_tool_calls(
            [tool_call("a", "pay", {"n": n})], counted.registry, state=state,
            approval_handler=lambda name, args: asked.append(args["n"]) is None,
        )
    assert "limit of 1 call " in outcomes[0].content
    assert asked == [0]


def test_run_conversation_applies_policies_across_turns(counted):
    counted.add("look", cache=True)
    counted.add("search", max_calls=1)
    counted.add("pay", requires_approval=True)
    turn = [tool_call(n, n, {"n": 1}) for n in ("look", "search", "pay")]
    client = FakeClient(tool_calls_response(*turn), tool_calls_response(*turn), text_response("done"))
    result = run_conversation(
        "hi", client=client, registry=counted.registry, approval_handler=lambda name, args: True
    )
    assert result.status == "ok"
    assert [[o.is_error for o in t] for t in result.tool_turns] == [[False] * 3, [False, True, False]]
    assert sorted(counted.runs) == [("look", 1), ("pay", 1), ("pay", 1), ("search", 1)]
    tool_messages = [m for m in client.calls[2]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_messages] == ["look", "search", "pay"] * 2


def test_run_conversation_denies_by_default(counted):
    counted.add("pay", requires_approval=True)
    client = FakeClient(tool_calls_response(tool_call("a", "pay", {"n": 1})), text_response("denied"))
    result = run_conversation("hi", client=client, registry=counted.registry)
    assert errors(result.tool_turns[0]) == [DENIED]
    assert counted.runs == []


@pytest.mark.parametrize("first, second", [("1e999", "null"), ("1e999", "-1e999"), ("1", "true")])
def test_cache_does_not_mix_up_similar_arguments(first, second):
    registry = ToolRegistry()

    @registry.register(cache=True)
    def show(value: Any) -> str:
        """Show the value."""
        return repr(value)

    calls = [tool_call(v, "show", f'{{"value": {v}}}') for v in (first, second)]
    a, b = execute_tool_calls(calls, registry)
    assert a.content != b.content


def test_arguments_that_cannot_be_a_cache_key_still_run():
    registry = ToolRegistry()

    @registry.register(cache=True)
    def size(value: Any) -> int:
        """Count the entries."""
        return len(value)

    [outcome] = execute_tool_calls([tool_call("a", "size", r'{"value": {"\ud800": 1}}')], registry)
    assert (outcome.content, outcome.is_error) == ("1", False)

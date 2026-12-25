"""Parallel execution, order and ids. See docs/decisions/02-parallel-execution.md."""

import threading
import time

import pytest

from tests.fakes import tool_call
from toolcall import ToolError, ToolRegistry, execute_tool_calls


@pytest.fixture
def registry():
    """Tools: `echo` returns n, `meet` needs three threads at once."""
    registry = ToolRegistry()
    barrier = threading.Barrier(3)

    @registry.register
    def echo(n: int, delay: float = 0) -> int:
        """Return n."""
        time.sleep(delay)
        if n < 0:
            raise ToolError("negative")
        return n

    @registry.register
    def meet(n: int) -> int:
        """Return n once three calls are running at the same time."""
        barrier.wait(timeout=5)
        return n

    return registry


def test_no_calls_returns_no_outcomes(registry):
    assert execute_tool_calls([], registry) == []


def test_calls_run_at_the_same_time(registry):
    # A sequential executor would never bring three threads to the barrier.
    calls = [tool_call(f"c{n}", "meet", {"n": n}) for n in range(3)]
    outcomes = execute_tool_calls(calls, registry, default_timeout_s=6)
    assert [o.content for o in outcomes] == ["0", "1", "2"]


def test_order_and_ids_match_the_calls_not_completion_order(registry):
    calls = [
        tool_call("slow", "echo", {"n": 1, "delay": 0.2}),
        tool_call("unknown", "nope", {}),
        tool_call("fails", "echo", {"n": -1}),
        tool_call("fast", "echo", {"n": 2}),
    ]
    outcomes = execute_tool_calls(calls, registry)
    assert [(o.tool_call_id, o.is_error) for o in outcomes] == [
        ("slow", False), ("unknown", True), ("fails", True), ("fast", False),
    ]
    assert outcomes[0].to_message() == {"role": "tool", "tool_call_id": "slow", "content": "1"}

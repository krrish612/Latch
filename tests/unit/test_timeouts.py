"""Tool timeouts and the batch deadline. See docs/decisions/04-retries-and-timeouts.md."""

import json
import threading
import time

import pytest

from tests.fakes import tool_call
from toolcall import ToolRegistry, execute_tool_calls


@pytest.fixture
def registry():
    """Tools: `hang` and `hang_briefly` block until the test ends, `echo` returns at once."""
    registry = ToolRegistry()
    release = threading.Event()

    @registry.register
    def hang() -> str:
        """Block."""
        release.wait(10)
        return "late"

    @registry.register(name="hang_briefly", timeout_s=0.1)
    def hang_briefly() -> str:
        """Block, with a short timeout of its own."""
        release.wait(10)
        return "late"

    @registry.register
    def echo(n: int) -> int:
        """Return n."""
        return n

    yield registry
    release.set()


def test_timeout_does_not_block_or_fail_siblings(registry):
    calls = [tool_call("a", "hang_briefly", {}), tool_call("b", "echo", {"n": 7})]
    start = time.monotonic()
    hung, ok = execute_tool_calls(calls, registry)
    assert time.monotonic() - start < 3  # the hung tool would hold on for 10 s
    assert json.loads(hung.content) == {"error": "hang_briefly timed out after 0.1s."}
    assert (ok.content, ok.is_error) == ("7", False)


def test_default_timeout_applies_when_the_tool_has_none(registry):
    [outcome] = execute_tool_calls([tool_call("a", "hang", {})], registry, default_timeout_s=0.1)
    assert outcome.is_error
    assert "timed out after 0.1s" in outcome.content


def test_batch_deadline_caps_the_whole_turn(registry):
    calls = [tool_call(str(i), "hang", {}) for i in range(3)]
    start = time.monotonic()
    outcomes = execute_tool_calls(calls, registry, default_timeout_s=8, batch_deadline_s=0.2)
    assert time.monotonic() - start < 3
    assert all("batch deadline of 0.2s" in o.content for o in outcomes)


def test_timeout_holds_even_when_an_earlier_call_is_slower():
    registry = ToolRegistry()

    @registry.register(name="slow")
    @registry.register(name="strict", timeout_s=0.1)
    def work(delay: float) -> str:
        """Sleep."""
        time.sleep(delay)
        return "done"

    calls = [tool_call("a", "slow", {"delay": 0.5}), tool_call("b", "strict", {"delay": 0.3})]
    slow, strict = execute_tool_calls(calls, registry)
    assert slow.content == "done"
    assert "strict timed out after 0.1s" in strict.content

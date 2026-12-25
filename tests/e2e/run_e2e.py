"""Run the 20 E2E prompts against the real Groq API. Makes real calls, so it is opt-in.

    RUN_E2E=1 python -m tests.e2e.run_e2e

See docs/decisions/05-testing-strategy.md.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any

from dotenv import load_dotenv

from tests.e2e.cases import CASES, Case
from toolcall import ConversationResult, Settings, ToolRegistry, run_conversation
from toolcall.client import make_client
from toolcall.errors import MissingAPIKeyError, truncate
from toolcall.tools import default_registry


@dataclass(frozen=True)
class CaseResult:
    case: Case
    failures: list[str]
    turns: int
    latency_s: float
    tool_calls: list[str]
    details: list[str]  # one line per tool call
    retry_waits: list[float]

    @property
    def passed(self) -> bool:
        return not self.failures


def check(case: Case, result: ConversationResult) -> list[str]:
    """Compare the tool-call pattern with the expectation. Never looks at the answer's wording."""
    failures = []
    if result.status != "ok":
        failures.append(f"status: {result.status} ({result.error})")
    calls = Counter(result.tool_calls)
    if case.expect_error:  # the model may retry, so expected counts are minimums
        tools_ok = calls.keys() == case.tools.keys() and all(calls[n] >= c for n, c in case.tools.items())
    else:
        tools_ok = calls == case.tools
    if not tools_ok:
        failures.append(f"tools: expected {case.tools}, got {dict(calls)}")
    if case.tools and result.max_parallel_calls < case.min_parallel:
        failures.append(f"parallel: expected {case.min_parallel} in one turn, got {result.max_parallel_calls}")
    if result.turns < case.min_turns:
        failures.append(f"turns: expected at least {case.min_turns}, got {result.turns}")
    if result.had_tool_error != case.expect_error:
        failures.append(f"error: expected a tool error: {case.expect_error}, got: {result.had_tool_error}")
    return failures


def call_details(result: ConversationResult) -> list[str]:
    """One line per tool call: arguments, error flag and output.

    Arguments come from the echoed assistant message, where invalid JSON appears as {}. The
    output then says that the JSON was invalid.
    """
    requests = [m["tool_calls"] for m in result.messages if m.get("tool_calls")]
    return [
        f"turn {turn}: {outcome.name}({truncate(call['function']['arguments'], 200)}) "
        f"is_error={outcome.is_error} -> {truncate(outcome.content, 200)}"
        for turn, (calls, outcomes) in enumerate(zip(requests, result.tool_turns), 1)
        for call, outcome in zip(calls, outcomes)
    ]


def run_case(case: Case, client: Any, registry: ToolRegistry, settings: Settings) -> CaseResult:
    retry_waits: list[float] = []

    def sleep(seconds: float) -> None:
        retry_waits.append(seconds)
        time.sleep(seconds)

    start = time.monotonic()
    result = run_conversation(
        case.prompt, client=client, registry=registry,
        settings=replace(settings, max_turns=case.max_turns), sleep=sleep,
    )
    latency = time.monotonic() - start  # includes any retry waits
    return CaseResult(
        case, check(case, result), result.turns, latency, result.tool_calls,
        call_details(result), retry_waits,
    )


def print_report(results: list[CaseResult]) -> None:
    print(f"\n{'case':<28}{'category':<10}{'result':<8}{'turns':>5}{'latency':>9}  tools called")
    print("-" * 90)
    for r in results:
        tools = ", ".join(f"{n} x{c}" for n, c in Counter(r.tool_calls).items()) or "-"
        print(f"{r.case.id:<28}{r.case.category:<10}{'PASS' if r.passed else 'FAIL':<8}"
              f"{r.turns:>5}{r.latency_s:>8.2f}s  {tools}")
        for failure in r.failures:
            print(f"    {failure}")
        if not r.passed:
            for detail in r.details:
                print(f"      {detail}")
            if r.retry_waits:
                print(f"      retries: {len(r.retry_waits)}, waited {sum(r.retry_waits):.1f}s")
    print("-" * 90)
    count = max(len(results), 1)
    print(f"{sum(r.passed for r in results)}/{len(results)} passed, "
          f"average {sum(r.turns for r in results) / count:.1f} turns, "
          f"{sum(r.latency_s for r in results) / count:.2f}s")


def main() -> int:
    """Exit code: 0 all passed, 1 some failed, 2 not run."""
    load_dotenv()
    if os.environ.get("RUN_E2E") != "1":
        print("Skipped: this makes real Groq API calls. Set RUN_E2E=1 to run it.")
        return 2
    settings = Settings.from_env()
    try:
        client = make_client(settings)
    except MissingAPIKeyError as exc:
        print(exc)
        return 2
    print(f"Running {len(CASES)} prompts against {settings.model}")
    registry = default_registry()
    results = []
    for case in CASES:
        results.append(run_case(case, client, registry, settings))
        print("." if results[-1].passed else "F", end="", flush=True)
    print_report(results)
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Run the 20 E2E prompts against the real Groq API. Makes real calls, so it is opt-in.

    RUN_E2E=1 python -m tests.e2e.run_e2e

See docs/decisions/05-testing-strategy.md.
"""

from __future__ import annotations

import os
import re
import time
from collections import Counter
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

import groq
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
    max_parallel: int
    rate_limits: list[str]  # the message of each 429

    @property
    def passed(self) -> bool:
        return not self.failures


def hide_organization(text: str) -> str:
    """Groq puts the account's organization id in its rate-limit messages."""
    return re.sub(r"org_\w+", "org_[redacted]", text)


def check(case: Case, result: ConversationResult) -> list[str]:
    """Compare the tool-call pattern with the expectation. Never looks at the answer's wording."""
    failures = []
    if result.status != "ok":
        failures.append(hide_organization(f"status: {result.status} ({result.error})"))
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


def printable(text: str) -> str:
    """Escape non-ASCII text: a Windows pipe cannot print most of it, and would end the run."""
    return text.encode("ascii", "backslashreplace").decode()


def call_details(result: ConversationResult) -> list[str]:
    """One line per tool call: arguments, error flag and output.

    Arguments come from the echoed assistant message, where invalid JSON appears as {}. The
    output then says that the JSON was invalid.
    """
    requests = [m["tool_calls"] for m in result.messages if m.get("tool_calls")]
    return [
        f"turn {turn}: {outcome.name}({truncate(printable(call['function']['arguments']), 200)}) "
        f"is_error={outcome.is_error} -> {truncate(printable(outcome.content), 200)}"
        for turn, (calls, outcomes) in enumerate(zip(requests, result.tool_turns), 1)
        for call, outcome in zip(calls, outcomes)
    ]


def run_case(case: Case, client: Any, registry: ToolRegistry, settings: Settings) -> CaseResult:
    retry_waits: list[float] = []

    def sleep(seconds: float) -> None:
        retry_waits.append(seconds)
        time.sleep(seconds)

    rate_limits: list[str] = []

    def create(**request: Any) -> Any:
        try:
            return client.chat.completions.create(**request)
        except groq.RateLimitError as exc:
            rate_limits.append(hide_organization(str(exc)))
            raise

    recording_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    start = time.monotonic()
    result = run_conversation(
        case.prompt, client=recording_client, registry=registry,
        settings=replace(settings, max_turns=case.max_turns), sleep=sleep,
    )
    latency = time.monotonic() - start  # includes any retry waits
    return CaseResult(
        case, check(case, result), result.turns, latency, result.tool_calls,
        call_details(result), retry_waits, result.max_parallel_calls, rate_limits,
    )


def tools_called(r: CaseResult) -> str:
    return ", ".join(f"{n} x{c}" for n, c in Counter(r.tool_calls).items()) or "-"


def print_case(r: CaseResult) -> None:
    """Print one finished case at once, so that it survives if the run is killed later."""
    print(f"{'PASS' if r.passed else 'FAIL'} {r.case.id} {r.latency_s:.2f}s tools=[{tools_called(r)}] "
          f"parallel={r.max_parallel} retries={len(r.retry_waits)} 429s={len(r.rate_limits)}", flush=True)
    for line in (*r.rate_limits, *r.failures, *(r.details if r.failures or r.case.expect_error else [])):
        print(f"    {truncate(line)}", flush=True)


def print_report(results: list[CaseResult]) -> None:
    print(f"\n{'case':<28}{'category':<10}{'result':<8}{'turns':>5}{'latency':>9}  tools called")
    print("-" * 90)
    for r in results:
        print(f"{r.case.id:<28}{r.case.category:<10}{'PASS' if r.passed else 'FAIL':<8}"
              f"{r.turns:>5}{r.latency_s:>8.2f}s  {tools_called(r)}")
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
    try:
        for case in CASES:
            results.append(run_case(case, client, registry, settings))
            print_case(results[-1])
    finally:  # an interrupted run still reports what it finished
        print_report(results)
        print(f"Finished {len(results)} of {len(CASES)} prompts", flush=True)
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""The conversation loop: request -> tool calls -> tool messages -> repeat.

See docs/decisions/README.md (flow), 02, 03 and 04.
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import groq

from toolcall.client import call_with_backoff
from toolcall.config import Settings
from toolcall.errors import ProviderError, ToolError
from toolcall.executor import (
    ApprovalHandler,
    RunState,
    ToolOutcome,
    execute_tool_calls,
    parse_arguments,
    read_field,
)
from toolcall.registry import ToolRegistry

log = logging.getLogger(__name__)

Status = Literal["ok", "max_turns", "truncated", "api_error"]

DEFAULT_SYSTEM_PROMPT = (
    "You are a precise assistant with access to tools. Use a tool whenever it can provide "
    "or compute the answer, and never invent tool results. When several independent lookups "
    "are needed, call all of those tools in the same turn. If a tool returns an \"error\", "
    "read it, then either retry with corrected arguments or explain the problem to the user. "
    "If no tool is relevant, answer directly."
)


@dataclass
class ConversationResult:
    status: Status
    text: str | None
    turns: int
    messages: list[dict[str, Any]]
    tool_turns: list[list[ToolOutcome]] = field(default_factory=list)
    error: str | None = None

    @property
    def tool_calls(self) -> list[str]:
        """Names of every tool called, in order."""
        return [o.name for turn in self.tool_turns for o in turn]

    @property
    def max_parallel_calls(self) -> int:
        """The most tool calls issued in a single turn."""
        return max((len(turn) for turn in self.tool_turns), default=0)

    @property
    def had_tool_error(self) -> bool:
        return any(o.is_error for turn in self.tool_turns for o in turn)


def _echo_arguments(raw: Any) -> str:
    """Arguments to echo back in the assistant message.

    Invalid JSON is replaced with "{}" so the *next* request is not rejected by the API. The
    model still learns what went wrong from the error in the matching tool message.
    """
    if isinstance(raw, dict):
        return json.dumps(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parse_arguments(raw)
            return raw
        except ToolError:
            pass
    return "{}"


def _assistant_message(message: Any, tool_calls: list[Any]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": read_field(message, "content"),
        "tool_calls": [
            {
                "id": read_field(call, "id") or f"missing_id_{i}",  # same fallback as the executor
                "type": "function",
                "function": {
                    "name": read_field(read_field(call, "function"), "name"),
                    "arguments": _echo_arguments(read_field(read_field(call, "function"), "arguments")),
                },
            }
            for i, call in enumerate(tool_calls)
        ],
    }


def run_conversation(
    prompt: str | list[dict[str, Any]],
    *,
    client: Any,
    registry: ToolRegistry,
    settings: Settings | None = None,
    system_prompt: str | None = DEFAULT_SYSTEM_PROMPT,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
    approval_handler: ApprovalHandler | None = None,
) -> ConversationResult:
    """Run the tool loop until the model answers, or a guard stops it.

    Never raises for model or API behaviour. The outcome is in `ConversationResult.status`.
    `approval_handler(name, args)` must return True for a `requires_approval` tool to run.
    """
    s = settings or Settings()
    if isinstance(prompt, str):
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
    else:
        messages = list(prompt)

    tools = registry.schemas()
    tool_turns: list[list[ToolOutcome]] = []
    state = RunState()

    for turn in range(1, s.max_turns + 1):
        try:
            response = call_with_backoff(
                client.chat.completions.create,
                settings=s,
                sleep=sleep,
                rng=rng,
                model=s.model,
                messages=messages,
                tools=tools,
                tool_choice="auto",
                parallel_tool_calls=True,
                temperature=s.temperature,
                max_completion_tokens=s.max_completion_tokens,
                timeout=s.request_timeout_s,
            )
        except (groq.GroqError, ProviderError) as exc:
            log.error("API call failed on turn %d: %s", turn, exc)
            return ConversationResult("api_error", None, turn, messages, tool_turns,
                                      error=f"{type(exc).__name__}: {exc}")

        choices = read_field(response, "choices") or []
        if not choices:
            return ConversationResult("api_error", None, turn, messages, tool_turns,
                                      error="Response contained no choices.")
        choice = choices[0]
        message = read_field(choice, "message")
        tool_calls = list(read_field(message, "tool_calls") or [])

        if tool_calls:
            messages.append(_assistant_message(message, tool_calls))
            outcomes = execute_tool_calls(
                tool_calls,
                registry,
                default_timeout_s=s.tool_timeout_s,
                batch_deadline_s=s.batch_deadline_s,
                max_workers=s.max_workers,
                state=state,
                approval_handler=approval_handler,
            )
            tool_turns.append(outcomes)
            messages.extend(o.to_message() for o in outcomes)
            continue

        text = read_field(message, "content") or ""
        messages.append({"role": "assistant", "content": text})
        status: Status = "truncated" if read_field(choice, "finish_reason") == "length" else "ok"
        return ConversationResult(status, text, turn, messages, tool_turns)

    log.warning("Stopped after max_turns=%d", s.max_turns)
    return ConversationResult("max_turns", None, s.max_turns, messages, tool_turns,
                              error=f"Stopped after {s.max_turns} turns without a final answer.")

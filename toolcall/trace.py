"""Record a conversation to JSON and replay it offline.

See docs/decisions/07-trace-and-replay.md.
"""

from __future__ import annotations

import copy
import json
import os
import time
from collections.abc import Collection
from dataclasses import asdict, dataclass, replace
from itertools import zip_longest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Literal

import groq
from pydantic import BaseModel, ConfigDict, ValidationError

from toolcall.config import Settings
from toolcall.errors import truncate
from toolcall.executor import ApprovalHandler, ToolOutcome, read_field
from toolcall.loop import ConversationResult, Status, run_conversation
from toolcall.registry import ToolRegistry
from toolcall.schema import ToolSpec

_POLICIES = ("timeout_s", "concurrency", "sync_group", "cache", "max_calls", "requires_approval")
_SKIPPED = "<skipped by toolcall.trace.replay>"


class TraceError(ValueError):
    """The file is not a trace this version can read."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TraceCall(_Model):
    """One tool call exactly as the model sent it, which may be malformed."""

    id: Any
    name: Any
    arguments: Any


class TraceResponse(_Model):
    content: Any
    finish_reason: Any
    tool_calls: list[TraceCall]


class TraceTurn(_Model):
    response: TraceResponse | None  # None: the API failed or sent no choices
    retry_waits: list[float]
    approvals: list[bool]  # the handler's decisions, in the order it was asked
    outcomes: list[ToolOutcome]


class TraceTool(_Model):
    definition: dict[str, Any]
    policies: dict[str, Any]


class Trace(_Model):
    version: Literal[1]
    settings: Settings
    tools: dict[str, TraceTool]
    messages: list[dict[str, Any]]  # what the conversation started with
    turns: list[TraceTurn]
    status: Status
    text: str | None


def _describe(spec: ToolSpec) -> dict[str, Any]:
    return {"definition": spec.to_groq(), "policies": {p: getattr(spec, p) for p in _POLICIES}}


def _record_response(response: Any) -> dict[str, Any] | None:
    choices = read_field(response, "choices") or []
    if not choices:
        return None
    message = read_field(choices[0], "message")
    calls = []
    for call in read_field(message, "tool_calls") or []:
        function = read_field(call, "function")
        calls.append({
            "id": read_field(call, "id"),
            "name": read_field(function, "name"),
            "arguments": read_field(function, "arguments"),
        })
    return {
        "content": read_field(message, "content"),
        "finish_reason": read_field(choices[0], "finish_reason"),
        "tool_calls": calls,
    }


def _build_trace(data: dict[str, Any], client: Any) -> Trace:
    """Validate the recorded data, with the API key blanked out wherever it appears."""
    text = json.dumps(data, default=str)
    for key in (getattr(client, "api_key", None), os.environ.get("GROQ_API_KEY")):
        if isinstance(key, str) and len(key) >= 8:  # a shorter value could match ordinary text
            text = text.replace(json.dumps(key)[1:-1], "[REDACTED]")
    return Trace.model_validate(json.loads(text))


def _client(create: Callable[..., Any]) -> Any:
    """The one part of a Groq client that the loop uses."""
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def record_conversation(
    prompt: str | list[dict[str, Any]],
    *,
    client: Any,
    registry: ToolRegistry,
    settings: Settings | None = None,
    sleep: Callable[[float], None] = time.sleep,
    approval_handler: ApprovalHandler | None = None,
    **options: Any,
) -> tuple[ConversationResult, Trace]:
    """Run `run_conversation()` with the same arguments, and also return a Trace of the run.

    The trace holds the prompt, model output and tool output in plain text. Only the API key is
    removed, so treat a trace as being as private as the conversation.
    """
    settings = settings or Settings()
    messages: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []

    def create(**request: Any) -> Any:
        if not turns:
            messages.extend(copy.deepcopy(request["messages"]))
        if not turns or turns[-1]["response"] is not None:  # a retry stays in the same turn
            turns.append({"response": None, "retry_waits": [], "approvals": [], "outcomes": []})
        response = client.chat.completions.create(**request)
        turns[-1]["response"] = _record_response(response)
        return response

    def recorded_sleep(seconds: float) -> None:
        turns[-1]["retry_waits"].append(seconds)
        sleep(seconds)

    def recorded_approval(name: str, args: dict[str, Any]) -> bool:
        assert approval_handler is not None
        approvals = turns[-1]["approvals"]
        approvals.append(False)  # stays False if the handler raises
        approvals[-1] = approval_handler(name, args) is True
        return approvals[-1]

    result = run_conversation(
        prompt, client=_client(create), registry=registry, settings=settings, sleep=recorded_sleep,
        approval_handler=recorded_approval if approval_handler else None, **options,
    )
    tool_turns = [turn for turn in turns if turn["response"] and turn["response"]["tool_calls"]]
    for turn, outcomes in zip(tool_turns, result.tool_turns):
        turn["outcomes"] = [asdict(outcome) for outcome in outcomes]
    return result, _build_trace({
        "version": 1,
        "settings": asdict(settings),
        "tools": {spec.name: _describe(spec) for spec in registry},
        "messages": messages,
        "turns": turns,
        "status": result.status,
        "text": result.text,
    }, client)


def save_trace(trace: Trace, path: str | Path) -> None:
    """Write a trace as JSON. Non-finite numbers are written as `Infinity` and `NaN`."""
    # Not model_dump_json(): it cannot encode lone surrogates, which a model can send.
    Path(path).write_text(json.dumps(trace.model_dump(), indent=2) + "\n", encoding="utf-8")


def load_trace(path: str | Path) -> Trace:
    """Read a trace. Raises TraceError if the file is not a valid one."""
    try:
        return Trace.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))
    except ValidationError as exc:
        # Field names only: the values may be private.
        fields = ", ".join(".".join(map(str, e["loc"])) or "<root>" for e in exc.errors()[:5])
        raise TraceError(f"Not a valid trace: check {fields}.") from None
    except (ValueError, RecursionError) as exc:
        raise TraceError(f"Not a valid trace: not readable as JSON ({type(exc).__name__}).") from None


@dataclass(frozen=True)
class ReplayReport:
    """How a replay differed from its trace."""

    result: ConversationResult
    drift: list[str]
    skipped: list[str]  # calls that were not run, so their output was not compared

    @property
    def ok(self) -> bool:
        return not self.drift


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _tool_drift(trace: Trace, registry: ToolRegistry) -> list[str]:
    drift = []
    for name, recorded in trace.tools.items():
        spec = registry.get(name)
        if spec is None:
            drift.append(f"tool {name}: no longer registered")
            continue
        now = _describe(spec)
        if _canonical(now["definition"]) != _canonical(recorded.definition):
            drift.append(f"tool {name}: definition changed")
        for policy, value in now["policies"].items():
            if value != recorded.policies.get(policy):
                drift.append(f"tool {name}: {policy} {recorded.policies.get(policy)} -> {value}")
    return drift


def _call_drift(where: str, old: ToolOutcome, new: ToolOutcome) -> list[str]:
    drift = []
    if old.name != new.name:
        drift.append(f"{where}: tool {old.name} -> {new.name}")
    if old.is_error != new.is_error:
        drift.append(f"{where}: is_error {old.is_error} -> {new.is_error}")
    if old.content != new.content:
        drift.append(f"{where}: output {truncate(old.content, 200)!r} -> {truncate(new.content, 200)!r}")
    return drift


def _without_running(trace: Trace, registry: ToolRegistry, skip_tools: Collection[str]) -> ToolRegistry:
    """A copy of the registry in which skipped tools and tools that need approval do nothing."""
    copied = ToolRegistry()
    for spec in registry:
        recorded = trace.tools.get(spec.name)
        needed_approval = recorded is not None and recorded.policies.get("requires_approval")
        if spec.name in skip_tools or spec.requires_approval or needed_approval:
            spec = replace(spec, fn=lambda **kwargs: _SKIPPED)
        copied._tools[spec.name] = spec
    return copied


def replay(trace: Trace, registry: ToolRegistry, *, skip_tools: Collection[str] = ()) -> ReplayReport:
    """Run the recorded model responses through the loop again and report what changed.

    Makes no API call. It does run your tools for real, except those that need approval and
    those in `skip_tools`: name any tool there that has side effects or uses the network.
    """
    unknown = sorted(set(skip_tools) - set(registry.names()))
    if unknown:
        raise ValueError(f"skip_tools names tools that are not registered: {', '.join(unknown)}")

    turns = iter(trace.turns)
    approvals: list[bool] = []

    def create(**request: Any) -> Any:
        turn = next(turns, None)
        if turn is None or turn.response is None:
            raise groq.GroqError("The trace has no response for this turn.")
        approvals[:] = turn.approvals
        recorded = turn.response
        calls = [
            {"id": c.id, "function": {"name": c.name, "arguments": c.arguments}} for c in recorded.tool_calls
        ]
        message = {"content": recorded.content, "tool_calls": calls}
        return {"choices": [{"finish_reason": recorded.finish_reason, "message": message}]}

    result = run_conversation(
        copy.deepcopy(trace.messages), client=_client(create), settings=trace.settings,
        registry=_without_running(trace, registry, skip_tools),
        approval_handler=lambda name, args: approvals.pop(0) if approvals else False,
    )

    drift = _tool_drift(trace, registry)
    skipped = []
    recorded_turns = [turn.outcomes for turn in trace.turns if turn.response and turn.response.tool_calls]
    for t, (before, after) in enumerate(zip_longest(recorded_turns, result.tool_turns, fillvalue=[]), 1):
        for c, (old, new) in enumerate(zip_longest(before, after), 1):
            where = f"turn {t}, call {c}"
            if old is None or new is None:
                drift.append(f"{where}: only in the {'replay' if old is None else 'trace'}")
            elif new.content == _SKIPPED:
                skipped.append(f"{where} ({new.name})")
            else:
                drift += _call_drift(f"{where} ({new.name})", old, new)
    if result.status != trace.status:
        drift.append(f"status: {trace.status} -> {result.status}")
    if result.text != trace.text:
        drift.append(f"final text: {truncate(str(trace.text), 200)!r} -> {truncate(str(result.text), 200)!r}")
    return ReplayReport(result, drift, skipped)

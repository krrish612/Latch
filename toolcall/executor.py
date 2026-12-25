"""Scheduling and execution of one turn's tool calls.

See docs/decisions/02-parallel-execution.md, 03-error-handling.md and 06-execution-policies.md.
"""

from __future__ import annotations

import copy
import json
import logging
import threading
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from pydantic import BaseModel, ValidationError

from toolcall.errors import ToolError, error_content, format_validation_error, truncate
from toolcall.registry import ToolRegistry
from toolcall.schema import ToolSpec

log = logging.getLogger(__name__)

ApprovalHandler = Callable[[str, dict[str, Any]], bool]
CacheKey = tuple[str, str]


@dataclass(frozen=True)
class ToolOutcome:
    """The result of one tool call, success or failure."""

    tool_call_id: str
    name: str
    content: str
    is_error: bool
    duration_s: float = 0.0

    def to_message(self) -> dict[str, str]:
        """The `role: tool` message sent back to Groq, keyed by the original call id."""
        return {"role": "tool", "tool_call_id": self.tool_call_id, "content": self.content}


@dataclass(eq=False)
class _Job:
    """One validated call, from waiting to finished."""

    index: int
    call_id: str
    spec: ToolSpec
    kwargs: dict[str, Any]
    cache_key: CacheKey | None
    # Both are set when the call starts.
    future: Future[tuple[str, bool]] = field(init=False)
    started: float = 0.0

    def conflicts_with(self, other: _Job) -> bool:
        """True if the two calls must not run at the same time."""
        if "exclusive" in (self.spec.concurrency, other.spec.concurrency):
            return True
        # An identical cacheable call waits, so that it can reuse the result.
        if self.cache_key is not None and self.cache_key == other.cache_key:
            return True
        return self.spec.sync_group is not None and self.spec.sync_group == other.spec.sync_group


@dataclass(eq=False)
class RunState:
    """What the execution policies remember between the turns of one conversation."""

    # Includes timed-out calls whose thread is still running.
    running: list[_Job] = field(default_factory=list)
    cache: dict[CacheKey, str] = field(default_factory=dict)
    calls: Counter[str] = field(default_factory=Counter)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def result_without_running(self, job: _Job) -> tuple[str, bool] | None:
        """The cached result or the limit error, or None if the call has to run."""
        if job.cache_key in self.cache:
            return self.cache[job.cache_key], False
        limit = job.spec.max_calls
        if limit is not None and self.calls[job.spec.name] >= limit:
            return error_content(
                f"{job.spec.name} has reached its limit of {limit} call{'s' if limit > 1 else ''} for "
                "this conversation. Do not call it again; use the results you already have."
            ), True
        return None


def read_field(obj: Any, name: str, default: Any = None) -> Any:
    """Read an attribute from an SDK object or a key from a plain dict."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _reject_constant(token: str) -> Any:
    raise ValueError(f"{token} is not allowed")


def parse_arguments(raw: Any) -> dict[str, Any]:
    """Parse `tool_call.function.arguments` (a JSON string) into a dict, or raise ToolError."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        raise ToolError(f"Tool arguments must be a JSON object string, got {type(raw).__name__}.")
    try:
        # parse_constant rejects the non-standard NaN / Infinity literals Python accepts.
        parsed = json.loads(raw, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise ToolError(f"Arguments are not valid JSON ({exc.msg} at position {exc.pos}).") from exc
    except ValueError as exc:
        raise ToolError(f"Arguments are not valid JSON ({exc}).") from exc
    except RecursionError as exc:
        raise ToolError("Arguments are nested too deeply.") from exc
    if not isinstance(parsed, dict):
        raise ToolError(f"Arguments must be a JSON object, got {type(parsed).__name__}.")
    return parsed


def _serialise(result: Any) -> str:
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"Tool returned a non-serialisable value ({type(result).__name__}).") from exc


def _run(job: _Job, state: RunState) -> tuple[str, bool]:
    """Runs in a worker thread. Never raises: every failure becomes (content, is_error=True)."""
    spec = job.spec
    try:
        content = _serialise(spec.fn(**job.kwargs))
        if job.cache_key is not None:
            with state.lock:
                state.cache[job.cache_key] = content
        return content, False
    except ToolError as exc:
        return error_content(str(exc)), True
    except Exception as exc:  # noqa: BLE001 - the whole point is to contain tool failures
        log.exception("Tool %s raised", spec.name)
        return error_content(f"{spec.name} failed: {type(exc).__name__}: {truncate(str(exc), 200)}"), True


def _cache_key(spec: ToolSpec, validated: BaseModel) -> CacheKey | None:
    """(tool name, canonical JSON of the validated arguments), or None if the call is not cacheable."""
    if not spec.cache:
        return None
    try:
        return spec.name, json.dumps(validated.model_dump(mode="json"), sort_keys=True)
    except (TypeError, ValueError):
        log.warning("Arguments of %s cannot be a cache key; running without the cache", spec.name)
        return None


def _approved(job: _Job, handler: ApprovalHandler | None) -> bool:
    """Ask the handler about one call. Anything but a plain True, including an exception, denies it."""
    if handler is None:
        log.warning("Tool %s needs approval but no approval_handler was given", job.spec.name)
        return False
    try:
        # A copy, so that the handler cannot change what runs after approving it. `is True`
        # also rejects the truthy coroutine an async handler would return.
        return handler(job.spec.name, copy.deepcopy(job.kwargs)) is True
    except Exception:  # noqa: BLE001 - fail closed
        log.exception("Approval handler failed for %s", job.spec.name)
        return False


def _prepare(
    call: Any, registry: ToolRegistry
) -> tuple[ToolSpec, dict[str, Any], CacheKey | None] | str:
    """Look up and validate one call. Returns (spec, kwargs, cache key) or an error message."""
    function = read_field(call, "function")
    name = read_field(function, "name")
    spec = registry.get(name) if isinstance(name, str) else None
    if spec is None:
        return f"Unknown tool '{name}'. Available tools: {', '.join(registry.names())}."
    try:
        args = parse_arguments(read_field(function, "arguments"))
    except ToolError as exc:
        return str(exc)
    try:
        validated = spec.args_model.model_validate(args)
    except ValidationError as exc:
        return format_validation_error(exc)
    kwargs = {k: getattr(validated, k) for k in type(validated).model_fields}
    return spec, kwargs, _cache_key(spec, validated)


def _start_ready(
    waiting: list[_Job], state: RunState, pool: ThreadPoolExecutor
) -> tuple[list[_Job], list[tuple[_Job, str, bool]]]:
    """Start every waiting call that conflicts with nothing ahead of it.

    Returns (started, settled). Settled calls came from the cache or hit their limit.
    """
    started: list[_Job] = []
    settled: list[tuple[_Job, str, bool]] = []
    blocked: list[_Job] = []
    with state.lock:
        state.running = [job for job in state.running if not job.future.done()]
        for job in waiting:
            if any(job.conflicts_with(other) for other in (*state.running, *blocked)):
                blocked.append(job)
                continue
            result = state.result_without_running(job)
            if result is not None:
                settled.append((job, *result))
                continue
            state.calls[job.spec.name] += 1
            job.started = time.monotonic()
            job.future = pool.submit(_run, job, state)
            state.running.append(job)
            started.append(job)
    waiting[:] = blocked
    return started, settled


def execute_tool_calls(
    tool_calls: Sequence[Any],
    registry: ToolRegistry,
    *,
    default_timeout_s: float = 5.0,
    batch_deadline_s: float = 15.0,
    max_workers: int = 8,
    state: RunState | None = None,
    approval_handler: ApprovalHandler | None = None,
) -> list[ToolOutcome]:
    """Run every tool call of one turn, concurrently unless a tool's policies say otherwise.

    Returns one ToolOutcome per call, in the same order as `tool_calls`, each carrying the
    original call id. Never raises for anything the model sent. Pass the same `state` for every
    turn of a conversation so that per-run policies hold across turns. `approval_handler` is
    called on this thread, before any tool of the turn starts, for tools with `requires_approval`.
    """
    if not tool_calls:
        return []

    state = state if state is not None else RunState()
    outcomes: list[ToolOutcome | None] = [None] * len(tool_calls)
    waiting: list[_Job] = []
    active: list[_Job] = []

    def finish(job: _Job, content: str, is_error: bool) -> None:
        duration = round(time.monotonic() - job.started, 4) if job.started else 0.0
        outcomes[job.index] = ToolOutcome(job.call_id, job.spec.name, content, is_error, duration)

    def timeout_of(job: _Job) -> float:
        return job.spec.timeout_s if job.spec.timeout_s is not None else default_timeout_s

    for i, call in enumerate(tool_calls):
        call_id = str(read_field(call, "id", "") or f"missing_id_{i}")
        name = str(read_field(read_field(call, "function"), "name", "") or "")
        prepared = _prepare(call, registry)
        if isinstance(prepared, str):
            outcomes[i] = ToolOutcome(call_id, name, error_content(prepared), True)
            continue
        job = _Job(i, call_id, *prepared)
        if job.spec.requires_approval:
            with state.lock:
                result = state.result_without_running(job)
            if result is not None and result[1]:  # over its limit: do not ask for nothing
                finish(job, *result)
                continue
            if not _approved(job, approval_handler):
                finish(job, error_content(
                    f"{job.spec.name} needs approval and was not approved, so it did not run. "
                    "Do not retry it; tell the user."
                ), True)
                continue
        waiting.append(job)

    # Starts after the approvals, so that a person can take their time.
    batch_deadline = time.monotonic() + batch_deadline_s
    pool = ThreadPoolExecutor(
        max_workers=max(1, min(len(tool_calls), max_workers)), thread_name_prefix="tool"
    )
    try:
        while waiting or active:
            started, settled = _start_ready(waiting, state, pool)
            active += started
            for job, content, is_error in settled:
                finish(job, content, is_error)
            if not (waiting or active):
                break
            wake_at = min([batch_deadline, *(job.started + timeout_of(job) for job in active)])
            wait(
                [job.future for job in state.running],
                timeout=max(0.0, wake_at - time.monotonic()),
                return_when=FIRST_COMPLETED,
            )

            now = time.monotonic()
            still_active: list[_Job] = []
            for job in active:
                own_deadline = job.started + timeout_of(job)
                if job.future.done():
                    finish(job, *job.future.result())
                elif now >= min(own_deadline, batch_deadline):
                    job.future.cancel()
                    hit_batch = batch_deadline <= own_deadline
                    limit = f"batch deadline of {batch_deadline_s}s" if hit_batch else f"{timeout_of(job)}s"
                    log.warning("Tool %s (%s) timed out after %s", job.spec.name, job.call_id, limit)
                    finish(job, error_content(f"{job.spec.name} timed out after {limit}."), True)
                else:
                    still_active.append(job)
            active = still_active

            if now >= batch_deadline:
                for job in waiting:
                    log.warning("Tool %s (%s) was not started", job.spec.name, job.call_id)
                    finish(job, error_content(
                        f"{job.spec.name} was not started: earlier calls used up the batch "
                        f"deadline of {batch_deadline_s}s."
                    ), True)
                waiting.clear()
    finally:
        # Never block the turn on a hung tool. Threads cannot be killed; see decision 04.
        pool.shutdown(wait=False, cancel_futures=True)

    return [o for o in outcomes if o is not None]

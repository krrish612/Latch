"""Parallel execution of one turn's tool calls.

See docs/decisions/02-parallel-execution.md and 03-error-handling.md.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Sequence

from pydantic import ValidationError

from toolcall.errors import ToolError, error_content, format_validation_error, truncate
from toolcall.registry import ToolRegistry
from toolcall.schema import ToolSpec

log = logging.getLogger(__name__)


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


def _run(spec: ToolSpec, kwargs: dict[str, Any]) -> tuple[str, bool]:
    """Runs in a worker thread. Never raises: every failure becomes (content, is_error=True)."""
    try:
        return _serialise(spec.fn(**kwargs)), False
    except ToolError as exc:
        return error_content(str(exc)), True
    except Exception as exc:  # noqa: BLE001 - the whole point is to contain tool failures
        log.exception("Tool %s raised", spec.name)
        return error_content(f"{spec.name} failed: {type(exc).__name__}: {truncate(str(exc), 200)}"), True


def _prepare(call: Any, registry: ToolRegistry) -> tuple[ToolSpec, dict[str, Any]] | str:
    """Look up and validate one call on the calling thread. Returns (spec, kwargs) or an error."""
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
    return spec, {k: getattr(validated, k) for k in type(validated).model_fields}


def execute_tool_calls(
    tool_calls: Sequence[Any],
    registry: ToolRegistry,
    *,
    default_timeout_s: float = 5.0,
    batch_deadline_s: float = 15.0,
    max_workers: int = 8,
) -> list[ToolOutcome]:
    """Run every tool call of one turn concurrently.

    Returns one ToolOutcome per call, in the same order as `tool_calls`, each carrying the
    original call id. Never raises for anything the model sent.
    """
    if not tool_calls:
        return []

    start = time.monotonic()
    batch_deadline = start + batch_deadline_s
    outcomes: list[ToolOutcome | None] = [None] * len(tool_calls)
    pending: list[tuple[int, str, str, ToolSpec, Future[tuple[str, bool]], float]] = []

    executor = ThreadPoolExecutor(
        max_workers=max(1, min(len(tool_calls), max_workers)), thread_name_prefix="tool"
    )
    try:
        for i, call in enumerate(tool_calls):
            call_id = str(read_field(call, "id", "") or f"missing_id_{i}")
            name = str(read_field(read_field(call, "function"), "name", "") or "")
            prepared = _prepare(call, registry)
            if isinstance(prepared, str):
                outcomes[i] = ToolOutcome(call_id, name, error_content(prepared), True)
                continue
            spec, kwargs = prepared
            submitted = time.monotonic()
            pending.append((i, call_id, name, spec, executor.submit(_run, spec, kwargs), submitted))

        for i, call_id, name, spec, future, submitted in pending:
            timeout = spec.timeout_s if spec.timeout_s is not None else default_timeout_s
            wait_until = min(submitted + timeout, batch_deadline)
            try:
                content, is_error = future.result(timeout=max(0.0, wait_until - time.monotonic()))
            except TimeoutError:
                future.cancel()
                hit_batch = batch_deadline <= submitted + timeout
                limit = f"batch deadline of {batch_deadline_s}s" if hit_batch else f"{timeout}s"
                log.warning("Tool %s (%s) timed out after %s", name, call_id, limit)
                content, is_error = error_content(f"{name} timed out after {limit}."), True
            outcomes[i] = ToolOutcome(
                call_id, name, content, is_error, round(time.monotonic() - submitted, 4)
            )
    finally:
        # Never block the turn on a hung tool. Threads cannot be killed; see decision 04.
        executor.shutdown(wait=False, cancel_futures=True)

    return [o for o in outcomes if o is not None]

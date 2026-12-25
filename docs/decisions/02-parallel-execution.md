# 02 — Parallel execution

**Status:** Proposed

## 1. What it is

When a response has `stop_reason == "tool_use"`, its `content` can contain **several** `tool_use` blocks. That happens with "weather in Paris and Tokyo", for example. `execute_tool_uses(blocks)`:

1. Submits one job per `tool_use` block to a `ThreadPoolExecutor` (`max_workers = min(len(blocks), MAX_WORKERS)`).
2. Waits on each future with its tool's timeout, all bounded by an overall batch deadline (see [04](04-retries-and-timeouts.md)).
3. Turns every outcome, success or failure, into a `tool_result` block:

```python
{"type": "tool_result", "tool_use_id": block.id, "content": "...", "is_error": False}
```

4. Returns the results **in the same order as the original `tool_use` blocks**. The loop sends them together as the content of **one** `user` message, right after the assistant message that requested them.

The assistant message itself is appended to `messages` unchanged, including any text blocks, before the tool results go in.

## 2. Why we chose this approach

- **Claude API requirement.** Each `tool_use` block needs a matching `tool_result` with the same `tool_use_id`, and the results must be in the `user` message that immediately follows. If any are missing or split across messages, the API returns a 400. Putting all results in one message is also what keeps Claude using parallel tool calls in later turns.
- **Latency.** Tools here are I/O-shaped (in production, weather, FX and stock lookups are network calls), so threads overlap the waiting. Two 1 s lookups take about 1 s instead of 2 s.
- **Isolation.** Each job catches its own exceptions, so one bad tool can't stop the others from returning results.
- **Simplicity.** The Anthropic sync client and our tools are synchronous. A thread pool adds concurrency without making the whole codebase async.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| Sequential execution | Correct but adds up latency. It also hides concurrency bugs until production. |
| `asyncio` + `AsyncAnthropic` | Better at very high fan-out, but it forces every tool to be async (or wrapped) and makes cancellation and testing more complex. Overkill for 5 tools. Revisit if tools go async-native. |
| `ProcessPoolExecutor` | Real CPU parallelism and killable workers, but pickling overhead, slow startup, and awkward Windows behaviour. None of our tools is CPU-bound. |
| One `user` message per result | Violates the API contract (see above). |
| `disable_parallel_tool_use: true` | Gives up the latency win and the test coverage of the parallel path. Still available through `tool_choice` if a deployment needs strict ordering. |

**Known costs:**
- **Threads can't be killed.** `future.result(timeout=...)` stops *waiting*, but the worker keeps running until the function returns. We use `executor.shutdown(wait=False, cancel_futures=True)` so a hung tool doesn't block the turn. Tools that do I/O must still pass their own socket timeouts. This is documented in [04](04-retries-and-timeouts.md).
- Tools must be thread-safe. The mock tools are pure functions. Any shared state (caches, clients) needs a lock or has to be thread-safe by construction.

## 4. Where it lives (planned)

| Item | Location |
|---|---|
| Batch executor | `toolcall/executor.py` → `execute_tool_uses(blocks, registry, *, batch_deadline_s) -> list[dict]` |
| Single-call wrapper | `toolcall/executor.py` → `_run_one(block, registry) -> dict` |
| Message assembly | `toolcall/loop.py` → `run_conversation()` (appends the assistant turn and then the single `user` turn) |
| Tests | `tests/unit/test_executor.py` (ordering, ID matching, concurrency timing, one failure does not affect the others) |

# 02 — Parallel execution

**Status:** Accepted (Groq). The original Anthropic-specific design is **Superseded**; see section 5.

## 1. What it is

An assistant message can contain **several** entries in `tool_calls`. That happens with "weather in Paris and Tokyo", for example. `execute_tool_calls(tool_calls, registry)`:

1. Looks up and validates each call on the calling thread, then submits the valid ones to a `ThreadPoolExecutor` (at most `Settings.max_workers` threads, default 8). Tools are parallel by default. A tool can opt into stricter scheduling, such as running alone; see [06](06-execution-policies.md).
2. Waits for whichever call finishes first, and enforces each tool's timeout and an overall batch deadline (see [04](04-retries-and-timeouts.md)).
3. Turns every outcome, success or failure, into a `ToolOutcome`, whose `to_message()` gives:

```python
{"role": "tool", "tool_call_id": call.id, "content": "..."}
```

4. Returns the outcomes **in the same order as the original `tool_calls`**. The loop appends one `role: tool` message per call, right after the assistant message that requested them.

The assistant message is rebuilt before the tool messages go in: same content, ids and names. Arguments that are not a valid JSON object are echoed as `{}`, so the next request is not rejected (see [03](03-error-handling.md)). A call with an empty id gets the same `missing_id_<n>` in both messages.

## 2. Why we chose this approach

- **API contract.** In the OpenAI-compatible format Groq uses, each entry in `tool_calls` needs its own `role: tool` message with the same `tool_call_id`. Always returning one outcome per call keeps that true even when a tool fails.
- **Latency.** Tools here are I/O-shaped (in production, weather, FX and stock lookups are network calls), so threads overlap the waiting. Two 1 s lookups take about 1 s instead of 2 s.
- **Isolation.** Each job catches its own exceptions, so one bad tool can't stop the others from returning results.
- **Simplicity.** The Groq sync client and our tools are synchronous. A thread pool adds concurrency without making the whole codebase async.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| Sequential execution | Correct but adds up latency. It also hides concurrency bugs until production. |
| `asyncio` + `AsyncGroq` | Better at very high fan-out, but it forces every tool to be async (or wrapped) and makes cancellation and testing more complex. Overkill for 5 tools. Revisit if tools go async-native. |
| `ProcessPoolExecutor` | Real CPU parallelism and killable workers, but pickling overhead, slow startup, and awkward Windows behaviour. None of our tools is CPU-bound. |
| One combined message for all results | Violates the API contract (see above). |
| `parallel_tool_calls=False` | Gives up the latency win. The loop always sends `True` to Groq; whether it has an effect depends on the model. |

**Known costs:**
- **Threads can't be killed.** A timeout stops *waiting*, but the worker keeps running until the function returns. We use `pool.shutdown(wait=False, cancel_futures=True)` so a hung tool doesn't block the turn. Tools that do I/O must still pass their own socket timeouts. This is documented in [04](04-retries-and-timeouts.md).
- **Parallel calls depend on the model.** In [Groq's support table](https://console.groq.com/docs/tool-use) (checked 2026-12-25), `llama-3.3-70b-versatile` and `qwen/qwen3.8-27b` support parallel tool use, and the `openai/gpt-oss-*` models do not.
- **Timeouts count queueing.** A tool's clock starts when it is submitted. With more than `max_workers` calls in one turn, a queued call can time out before it starts.
- **A hung tool delays process exit.** Python joins pool threads at interpreter shutdown.
- Tools must be thread-safe. The mock tools are pure functions. Any shared state (caches, clients) needs a lock or has to be thread-safe by construction. A tool that cannot be made safe can use `concurrency="exclusive"` or a `sync_group` ([06](06-execution-policies.md)).

## 4. Where it lives

| Item | Location |
|---|---|
| Batch executor | `toolcall/executor.py` → `execute_tool_calls(tool_calls, registry, *, default_timeout_s, batch_deadline_s, max_workers, state, approval_handler) -> list[ToolOutcome]` |
| Scheduling | `toolcall/executor.py` → `_start_ready(waiting, state, pool)`, `_Job.conflicts_with(other)` |
| Lookup and validation | `toolcall/executor.py` → `_prepare(call, registry)` |
| Worker wrapper | `toolcall/executor.py` → `_run(job, state)` |
| Message assembly | `toolcall/loop.py` → `run_conversation()`, `_assistant_message()`, `_echo_arguments()` |
| Tests | `tests/unit/test_executor.py`, `tests/unit/test_loop.py` |

## 5. Superseded design

This record was first written for the Anthropic Messages API, before any code existed. The project moved to Groq before implementation, so the left column was never built.

| Original (**Superseded**) | Current (**Accepted**) |
|---|---|
| `tool_use` blocks in the assistant content | `tool_calls` on the assistant message |
| All `tool_result` blocks in one `user` message | One `role: tool` message per call |
| `tool_use_id` | `tool_call_id` |
| `disable_parallel_tool_use` | `parallel_tool_calls` |

## 6. Step-by-Step Implementation Log

1. Wrote `tests/unit/test_executor.py` (3 tests) and the first 5 tests of `tests/unit/test_loop.py`.
2. **Bug caught:** a call with an empty id was echoed with the empty id, while its tool message used `missing_id_0`. The API needs the two to match.
3. **Fix:** `_assistant_message` in `toolcall/loop.py` now uses the same `missing_id_<n>` fallback as the executor.
4. **Choice:** prove that calls overlap with a three-party `threading.Barrier`. A sequential executor can never pass it, whatever the machine's speed.
5. **Shortcut rejected:** comparing total run time with the sum of the delays. That is flaky on a busy machine.
6. **Left as is:** queueing counts towards a tool's timeout. It needs more than 8 calls in one turn, and a fix would change how the executor tracks time. Listed under known costs.
7. **Extended by [06](06-execution-policies.md):** the submit-all-then-wait-in-order loop became a small scheduler. The default is still parallel. The new loop also fixed a gap: a call that overran its own timeout used to count as a success if an earlier call was slower.

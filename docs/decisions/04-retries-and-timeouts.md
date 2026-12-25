# 04 — Retries and timeouts

**Status:** Proposed

## 1. What it is

Three separate guards, one per layer:

**a) API retries: `call_with_backoff()`**
- Retries on `429 rate_limit_error`, `529 overloaded_error`, `5xx`, and connection or timeout errors.
- Does **not** retry other `4xx` errors (400 invalid request, 401, 403, 404). Those are bugs or configuration problems, and retrying won't fix them.
- Delay = `min(cap, base * 2**attempt)` with full jitter (`random.uniform(0, delay)`). If the response has a `retry-after` header, the delay is at least that value.
- Defaults: `base=1s`, `cap=30s`, `max_retries=5`. When retries run out, the loop returns `status="api_error"` (see [03](03-error-handling.md)).
- The SDK client is built with `max_retries=0`, so retries happen in exactly one place and are fully visible in logs and tests.

**b) Tool timeouts: inside `execute_tool_uses()`**
- Each tool has a timeout (`ToolSpec.timeout_s`, default 5 s), passed to `future.result(timeout=...)`.
- The whole batch also has a deadline (default 15 s), so a 10-tool batch can't take 10 × 5 s.
- A timed-out call becomes an `is_error` result. The other results in the batch are still returned.

**c) Loop guard: `run_conversation(max_turns=8)`**
- Counts API round-trips. When it reaches the cap, the loop stops and returns `status="max_turns"` along with the transcript so far.

## 2. Why we chose this approach

- **Rate limits are expected, not exceptional.** Under load, 429 and 529 are normal. Exponential backoff with jitter is the standard way to avoid synchronised retry storms, and honouring `retry-after` uses the server's own guidance.
- **One retry layer.** Retrying in both the SDK and our wrapper multiplies attempts (2 SDK × 5 ours = 10+ hidden calls) and makes latency unpredictable. Owning the retries makes them testable with a fake clock.
- **Tools fail slowly as well as loudly.** A hung network call is worse than an exception, because it holds the conversation open. Per-tool timeouts turn "slow" into a normal error the model can handle.
- **The model can loop.** Repeated failing tool calls, or chained calls that never converge, would otherwise burn tokens without limit. A turn cap bounds cost and latency.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| Rely on the SDK's built-in retries | They work, but they're less visible, harder to assert in tests, and easy to double up with our own. Acceptable fallback if we drop the wrapper. |
| `tenacity` or `backoff` libraries | Fine libraries, but they add a dependency for about 30 lines we test directly. Revisit if retry policies multiply. |
| Fixed-interval retries | Synchronised clients hit the rate limit at the same moment. Exponential backoff with jitter avoids that. |
| Retry every error | Retrying a 400 just repeats a bug. |
| `signal.alarm` timeouts | Unix-only, main-thread-only. Not usable in a thread pool or on Windows. |
| Killing hung threads | Python has no safe way to kill a thread. See below. |
| No turn cap | Unbounded cost. |

**Known costs:**
- **Timeouts are cooperative.** A timed-out thread keeps running in the background until its function returns. We shut the executor down with `wait=False, cancel_futures=True` so the turn moves on, but a truly hung tool still holds a thread. Real I/O tools **must** set their own socket or HTTP timeouts, below `timeout_s`. If a tool ever needs to be truly killable, move it to a subprocess.
- `max_turns=8` is a guess. The E2E chained-call prompts should need at most 3–4 turns, so 8 leaves headroom. Tune it from the E2E turn-count data.
- Jitter makes retry timing non-deterministic, so tests inject the RNG and sleep function.

## 4. Where it lives (planned)

| Item | Location |
|---|---|
| API retry wrapper | `toolcall/client.py` → `call_with_backoff(client, *, sleep=time.sleep, rng=random.random, **kwargs)` |
| Retryable classification | `toolcall/client.py` → `_is_retryable(exc) -> bool`, `_retry_after_seconds(exc) -> float \| None` |
| Client construction | `toolcall/client.py` → `make_client()` (`Anthropic(max_retries=0)`, key from the `ANTHROPIC_API_KEY` env var) |
| Tool and batch timeouts | `toolcall/executor.py` → `execute_tool_uses(..., batch_deadline_s=15.0)`; `ToolSpec.timeout_s` in `toolcall/registry.py` |
| Turn guard | `toolcall/loop.py` → `run_conversation(prompt, *, max_turns=8)` |
| Config defaults | `toolcall/config.py` → `Settings` |
| Tests | `tests/unit/test_client_retry.py` (fake sleep, `retry-after`, non-retryable 4xx), `tests/unit/test_timeouts.py`, `tests/unit/test_loop.py` (max-turn guard) |

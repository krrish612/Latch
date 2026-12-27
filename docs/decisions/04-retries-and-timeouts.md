# 04 — Retries and timeouts

**Status:** Accepted (Groq). The original Anthropic-specific design is **Superseded**; see section 5.

## 1. What it is

Four separate guards:

**a) API retries: `call_with_backoff()`**
- Retries on `408`, `409`, `429`, `5xx`, and connection or timeout errors.
- Also retries a `400` with code `tool_use_failed`. Groq returns it when the model produces a malformed tool call, which is sampling variance and not a bug in our request.
- Does **not** retry other `4xx` errors (400 invalid request, 401, 403, 404). Those are bugs or configuration problems, and retrying won't fix them.
- Delay = `min(cap, base * 2**attempt)` with full jitter (`random.uniform(0, delay)`). If the response has a `retry-after-ms` or `retry-after` header (in seconds), the delay is at least that value. If the server asks for more than `max_retry_after_s` (60 s, for example a daily quota), we give up at once.
- Defaults: `base=1s`, `cap=30s`, `max_retries=5`. When retries run out, the loop returns `status="api_error"` (see [03](03-error-handling.md)).
- Each request is sent with `Settings.request_timeout_s` (default 60 s). It replaces any timeout set on the client.
- The SDK client is built with `max_retries=0`, so retries happen in exactly one place and are fully visible in logs and tests.

**b) Tool timeouts: inside `execute_tool_calls()`**
- Each tool has a timeout (`ToolSpec.timeout_s`, default 5 s). `execute_tool_calls()` enforces it from the moment the call is submitted, however slow the other calls are. Time spent waiting behind an exclusive call, a sync group or an identical cached call does not count ([06](06-execution-policies.md)).
- The whole batch also has a deadline (default 15 s), so a 10-tool batch can't take 10 × 5 s.
- A timed-out call becomes an error outcome. The other results in the batch are still returned.

**c) Loop guard: `Settings.max_turns` (default 8)**
- Counts API round-trips. When it reaches the cap, the loop stops and returns `status="max_turns"` along with the transcript so far.

**d) Output limit: `Settings.max_completion_tokens` (default 512)**
- Sent with every request. Groq checks this number, not the tokens actually used, against the account's output tokens per minute. In a live run, an on-demand account with a limit of 1,000 had requests for 1,024 rejected with `429` "Request too large".

## 2. Why we chose this approach

- **Rate limits are expected, not exceptional.** Under load, 429 and 503 are normal. Exponential backoff with jitter is the standard way to avoid synchronised retry storms, and honouring `retry-after` uses the server's own guidance.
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
- **The default model is a preview model.** `DEFAULT_MODEL` is `qwen/qwen3.8-27b`. Groq says [preview models](https://console.groq.com/docs/models) are for evaluation and may be withdrawn at short notice. It was chosen because, in Groq's tables on 2026-12-25, it was the model open to all accounts that supports parallel tool calls ([02](02-parallel-execution.md)). `GROQ_MODEL` overrides it.
- `max_turns=8` is a guess. The E2E chained-call prompts should need at most 3–4 turns, so 8 leaves headroom. Tune it from the E2E turn-count data.
- **Answers longer than 512 tokens are cut off** and returned as `status="truncated"`. A tool call could be cut off too; we have not seen how Groq reports that. Accounts with a higher limit can raise the setting.
- **512 does not end rate limits.** Two requests in one minute can still pass 1,000 tokens, so the retries above are still needed. The same account also has a limit of 7,000 input tokens per minute, which caused retries in the fourth live run.
- **512 has no complete live run yet.** Runs 3 and 4 used it without a "Request too large" error, but both stopped early ([build log](../BUILD_LOG.md), iteration 13).
- Jitter makes retry timing non-deterministic, so tests inject the RNG and sleep function.

## 4. Where it lives

| Item | Location |
|---|---|
| API retry wrapper | `toolcall/client.py` → `call_with_backoff(create, *, settings, sleep, rng, **kwargs)` |
| Delay calculation | `toolcall/client.py` → `compute_delay(attempt, base, cap, rng)` |
| Retryable classification | `toolcall/client.py` → `is_retryable(exc)`, `retry_after_seconds(exc)` |
| Client construction | `toolcall/client.py` → `make_client()` (`groq.Groq(max_retries=0)`, key from `GROQ_API_KEY` in the environment or `.env`) |
| Tool and batch timeouts | `toolcall/executor.py` → `execute_tool_calls()`; `ToolSpec.timeout_s` in `toolcall/schema.py` |
| Request timeout | `toolcall/loop.py` → `run_conversation()` |
| Turn guard | `toolcall/loop.py` → `run_conversation()` |
| Defaults and `GROQ_MODEL` override | `toolcall/config.py` → `Settings`, `Settings.from_env()` |
| Tests | `tests/unit/test_client_retry.py`, `tests/unit/test_executor.py` (timeouts), `tests/unit/test_loop.py` (turn guard), `tests/unit/test_config.py` |

## 5. Superseded design

This record was first written for the Anthropic Messages API, before any code existed. The project moved to Groq before implementation, so the left column was never built. The default model is the exception: it was in the code and was replaced later.

| Original (**Superseded**) | Current (**Accepted**) |
|---|---|
| Retry `529 overloaded_error` | Retry any `5xx`, and `400` with code `tool_use_failed` |
| `Anthropic(max_retries=0)`, key in `ANTHROPIC_API_KEY` | `groq.Groq(max_retries=0)`, key in `GROQ_API_KEY` |
| Default model `llama-3.3-70b-versatile` | Default model `qwen/qwen3.8-27b`. Groq [shut the old one down](https://console.groq.com/docs/deprecations) for free and developer accounts on 2026-08-16 |

## 6. Step-by-Step Implementation Log

1. Wrote `tests/unit/test_client_retry.py`, `test_timeouts.py` and `test_config.py`, and added the turn guard and API failure tests to `test_loop.py`.
2. **Bug caught:** `Settings.from_env()` ignored `GROQ_MODEL` in `.env`, although `.env.example` offers it there. **Fix:** it now calls `load_dotenv()` first, as `make_client()` does.
3. The retry and timeout tests passed on the first run. Checked them against a broken copy (no jitter or cap, `retry-after` ignored, no batch deadline): 5 tests failed, as they should.
4. **Choice:** inject `sleep` and `rng`, so retry tests take no real time and check exact delays.
5. **Choice:** the hung-tool tests wait on an event that is released when the test ends, so no thread is left running.
6. **Shortcut rejected:** changing the default model here. Groq has retired it for most accounts, but the replacement is the project owner's choice.
7. **Later change:** the owner approved a new default, `qwen/qwen3.8-27b`. The test was changed first and failed on the old model.
8. **Later change:** `max_completion_tokens` went from 1024 to 512, after two prompts in the second live run used up all 5 retries on "Request too large". The test was written first and failed on 1024.
9. **Later change:** the loop now sends `request_timeout_s` with each request. Before, only `make_client()` used it, so it had no effect on a client you built yourself, including every OpenAI and Anthropic client ([08](08-provider-adapters.md)).

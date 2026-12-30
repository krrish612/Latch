# 05 — Testing strategy

**Status:** Accepted (Groq). The original Anthropic-specific design is **Superseded**; see section 5.

## 1. What it is

Two suites with different jobs:

**a) Unit suite (`pytest`, zero API calls)**
- Tests schema generation, each tool, every error path in [03](03-error-handling.md), executor ordering and concurrency, the retry logic, and the turn guard.
- The Groq client is replaced by a `FakeClient` that returns scripted responses (for example: turn 1 → two tool calls; turn 2 → a text answer). Tests assert on the exact `messages` the loop would have sent.
- Time and randomness are injected (`sleep`, `rng`), so retry tests run instantly and give the same result every run.
- Network access is blocked for the whole session by a `conftest.py` fixture that patches the `socket` connect functions to raise. Any accidental real call fails the test.

**b) E2E suite (20 real prompts, opt-in)**
- `python -m tests.e2e.run_e2e` sends 20 prompts to the real API. It refuses to start unless `GROQ_API_KEY` is set and `RUN_E2E=1`.
- Each case in `cases.py` states its expectation as data, for example:

```python
Case("parallel-weather", "parallel", "What's the weather in Paris and in Tokyo?",
     {"get_weather": 2}, min_parallel=2)
```

- Categories: single call (4), parallel calls (4), bad args and edge cases (5), chained calls (4), no-tool (3).
- For each case it records pass/fail, which check failed, latency (including retry waits), turn count and the tools called, then prints a summary table.
- **Live output:** each case is printed and flushed as it finishes, with its parallel calls, retries and `429` messages (organization id hidden). A killed run keeps those lines. An interrupted run (Ctrl+C or an exception) also prints the summary of the finished cases.
- **Pass criteria check behaviour, not wording:** the run ended with `status="ok"`; the right tools were called the right number of times; parallel cases issued their calls in one turn; chained cases took enough turns; error cases, and only those, produced a tool error. Error cases may retry the same tool.
- A failed case also prints each tool call's arguments, error flag and output (cut to 200 characters), and how long it waited for retries. An error case prints its calls in the live output even when it passes. Non-ASCII text in these lines is escaped, because a Windows cp1252 pipe cannot print it. **The escaping is tested offline only.**
- The runner's own checks are unit-tested offline.
- **First live run:** 19 of 20 passed on `qwen/qwen3.8-27b`. The [build log](../BUILD_LOG.md) (iteration 9) has the details.
- **Second live run:** 17 of 20 passed (iteration 11). `error-negative-root` failed again, and the new output showed that the model had sent `16` instead of `-16`. The other two failures were rate limits ([04](04-retries-and-timeouts.md)).
- **Third and fourth live runs:** both stopped early (iteration 13). The fourth passed 15 of the 16 cases it finished.
- **Sixth live run** (iteration 17; the fifth, for the provider adapters, was blocked): all 20 prompts finished without crashing in 321 s, and **18 of 20 passed**.
  - All 5 tools were called. 4 of 4 parallel cases passed, with 2, 3, 2 and 3 calls in one turn, and 4 of 5 error cases passed.
  - 36 rate-limit retries, all naming the limit of 7,000 input tokens per minute. No "Request too large" errors and no truncated answers.
  - Both failures were wrong arguments from the model. `single-weather` sent `巴黎` (Paris), got a safe error and retried with `Paris`. `error-negative-root` sent `16` instead of `-16`, so the tool returned 4.0 with `is_error=False`. The arguments in run 4 were not logged, so that failure stays unexplained.
- No prompt covers wrong types, missing fields, malformed JSON or unknown tools. **Those are verified offline only.**
- No prompt covers the execution policies in [06](06-execution-policies.md) or trace recording in [07](07-trace-and-replay.md).

## 2. Why we chose this approach

- **Unit tests must be free, fast and deterministic.** No API key, no cost, no flakiness, so they can run in CI on every change. The scripted fake client is what makes multi-turn and parallel paths testable offline.
- **Blocking the network enforces the "zero API calls" requirement** mechanically, instead of trusting it.
- **E2E checks the part we can't mock:** whether the model actually chooses the right tools, calls them in parallel when it should, and recovers from error results. That depends on our schema descriptions, so only a real model can test it.
- **Mock tool data** (fixed weather, FX rates, stock prices) means E2E failures point to our layer or the model's behaviour, not a third-party API being down.
- **Latency and turn counts** give us data for tuning `max_turns`, timeouts and tool descriptions ([04](04-retries-and-timeouts.md)).

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| Record and replay real API responses (`vcrpy`) | Cassettes go stale as models change and can hide drift. A scripted fake is clearer about what each test covers. |
| Mock at the HTTP layer (`respx`) | Couples tests to the SDK's internals. Faking at the client-method boundary is enough. |
| Run E2E in CI on every commit | Costs money, is non-deterministic, and is rate-limited. Run it on demand or nightly instead. |
| Assert exact answer text in E2E | Model wording varies between runs and versions, so tests would be brittle. We assert behaviour and key values. |
| An LLM-as-judge grader | Adds cost and its own variance. Structural assertions cover our requirements. Revisit if we need to grade answer quality. |

**Known costs:**
- E2E results are probabilistic. A single failure may be model variance, so rerun before treating it as a bug.
- The fake client can drift from the real response shape. To limit this, it builds responses from the SDK's own types (`groq.types.chat.ChatCompletion`), not plain dicts.

## 4. Where it lives

| Item | Location |
|---|---|
| Fake client and response builders | `tests/fakes.py` → `FakeClient`, `tool_calls_response()`, `text_response()`, `status_error()` |
| Network block | `tests/conftest.py` → `_block_network` (autouse, session scope) |
| Unit tests | `tests/unit/` → `test_schema.py`, `test_tools.py`, `test_calculator.py`, `test_errors.py`, `test_executor.py`, `test_timeouts.py`, `test_client_retry.py`, `test_config.py`, `test_loop.py`, `test_network_block.py`, `test_e2e_runner.py` |
| E2E cases | `tests/e2e/cases.py` → `Case`, `CASES` |
| E2E runner and report | `tests/e2e/run_e2e.py` → `main()`, `run_case()`, `check()`, `call_details()`, `printable()`, `hide_organization()`, `print_case()`, `print_report()` |
| Commands | `python -m pytest` (unit) · `RUN_E2E=1 python -m tests.e2e.run_e2e` (E2E) |

## 5. Superseded design

This record was first written for the Anthropic Messages API, before any code existed. The project moved to Groq before implementation, so the left column was never built.

| Original (**Superseded**) | Current (**Accepted**) |
|---|---|
| Fakes built from `anthropic.types` | Fakes built from `groq.types.chat` |
| E2E needs `ANTHROPIC_API_KEY` | E2E needs `GROQ_API_KEY` |
| Runner supports `--repeat N` and writes `e2e_report.json` | Runner prints a summary table; rerun by hand |

## 6. Step-by-Step Implementation Log

1. Wrote `tests/unit/test_network_block.py`, which proves that both ways of opening a connection are blocked. With the blocker removed in a copy, it fails.
2. Wrote `tests/unit/test_e2e_runner.py` before the runner existed. It failed on the missing module, then passed once `tests/e2e/cases.py` and `run_e2e.py` were added.
3. **Choice:** test the runner's pass/fail logic offline with the scripted client, including nine ways a case can fail. Otherwise a broken check would only show up during a paid run.
4. **Choice:** error cases accept repeated calls to the same tool, because a model may retry. All other cases need exact call counts.
5. **Shortcut rejected:** checking the answer's wording, which changes between runs and models.
6. **Dropped from the original plan:** `--repeat N` and the JSON report. The summary table covers what is needed now.
7. **Not done at that point:** no live Groq call was made, so the 20 prompts were untested against a real model.
8. **Gap found by the first live run:** `error-negative-root` failed, but the report did not show what the model had sent. Failed cases now print their tool calls. The runner reads them from the `ConversationResult`, so `toolcall/` did not change.
9. **Gap found by the fourth live run:** it was stopped during case 17 and lost its details, because the report was printed only at the end. Each case is now flushed as it finishes, and `main()` prints the summary in a `finally` block.
10. **Bug found by the sixth live run:** the model sent a non-ASCII argument. The run had forced UTF-8 output; without that, a Windows cp1252 pipe would have crashed the runner. `printable()` now escapes such text.

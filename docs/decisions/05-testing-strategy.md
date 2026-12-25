# 05 — Testing strategy

**Status:** Proposed

## 1. What it is

Two suites with different jobs:

**a) Unit suite (`pytest`, zero API calls)**
- Tests schema generation, each tool, every error path in [03](03-error-handling.md), executor ordering and concurrency, the retry logic, and the turn guard.
- The Anthropic client is replaced by a `FakeClient` that returns scripted responses (for example: turn 1 → two `tool_use` blocks; turn 2 → `end_turn` text). Tests assert on the exact `messages` the loop would have sent.
- Time and randomness are injected (`sleep`, `rng`), so retry tests run instantly and give the same result every run.
- Network access is blocked for the whole session by a `conftest.py` fixture that patches `socket.socket.connect` to raise. Any accidental real call fails the test.

**b) E2E suite (20 real prompts, opt-in)**
- `python -m tests.e2e.run_e2e` sends 20 prompts to the real API. It is skipped unless `ANTHROPIC_API_KEY` is set and `RUN_E2E=1`.
- Each case states its expectation as data, for example:

```python
Case(id="parallel-weather", prompt="Weather in Paris and Tokyo?",
     expect_tools={"get_weather": 2}, expect_parallel=True, max_turns=3)
```

- Categories: single call (4), parallel calls (4), bad args and edge cases (5), chained calls (4), no-tool (3).
- For each case it records: pass/fail, which assertion failed, end-to-end latency, turn count, and tool calls made. It prints a summary table and writes `e2e_report.json`.
- **Pass criteria check behaviour, not wording:** the right tools were called (by name and count), the parallel cases issued multiple `tool_use` blocks in one turn, error cases produced an `is_error` result *and* the run still finished with `status="ok"`, and no-tool prompts made zero tool calls. Answer text is checked only for key values that come from the fixtures (for example, that the mocked FX rate appears).

## 2. Why we chose this approach

- **Unit tests must be free, fast and deterministic.** No API key, no cost, no flakiness, so they can run in CI on every change. The scripted fake client is what makes multi-turn and parallel paths testable offline.
- **Blocking the network enforces the "zero API calls" requirement** mechanically, instead of trusting it.
- **E2E checks the part we can't mock:** whether Claude actually chooses the right tools, calls them in parallel when it should, and recovers from `is_error` results. That depends on our schema descriptions, so only a real model can test it.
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
- E2E results are probabilistic. A single failure may be model variance, so the runner supports `--repeat N` and reports the pass rate per case.
- The fake client can drift from the real response shape. To limit this, it builds responses from the SDK's own types (`anthropic.types.Message`, `ToolUseBlock`, `TextBlock`), not plain dicts.

## 4. Where it lives (planned)

| Item | Location |
|---|---|
| Fake client and response builders | `tests/fakes.py` → `FakeClient`, `tool_use_response(...)`, `text_response(...)` |
| Network block | `tests/conftest.py` → `_block_network` (autouse, session scope) |
| Unit tests | `tests/unit/test_schema.py`, `test_executor.py`, `test_errors.py`, `test_calculator.py`, `test_client_retry.py`, `test_timeouts.py`, `test_loop.py` |
| E2E cases | `tests/e2e/cases.py` → `CASES: list[Case]` |
| E2E runner and report | `tests/e2e/run_e2e.py` → `main()`, `run_case(case) -> CaseResult`, `print_report(results)` |
| Commands | `pytest` (unit) · `RUN_E2E=1 python -m tests.e2e.run_e2e [--repeat N]` (E2E) |

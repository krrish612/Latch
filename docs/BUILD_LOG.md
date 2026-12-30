# Build log

What was done in each step, what was skipped, and the evidence. The reasoning behind the design is in [decisions/](decisions/README.md).

**How this was run.** The core code in `toolcall/` existed before iteration 0, without tests. The tests, fixes and docs were first drafted in one pass. They were then set aside and replayed from a clean `main`, one loop at a time, so each loop has its own red and green run. Tests that passed against the existing code on the first run are reported that way, not as red-green.

**Audit method.** The `Claude-BugHunter` plugin is installed but could not be loaded as a skill in this session. Three of its checklists (`hunt-exceptional-conditions`, `hunt-race-condition`, `hunt-source-leak`) were read from disk and applied by hand. They target web applications, so only the general ideas applied: malformed input, oversized values, concurrency windows and leaked secrets.

Each entry names its commit by title.

## Iteration 0: baseline, branch and audit

- **What we did:** read `toolcall/`, `tests/`, `CLAUDE.md` and `docs/decisions/`. Created the branch `feat/tests-docs-and-build-log`. Audited `toolcall/` and found these defects:

  | # | Location | Defect | Fixed in |
  |---|---|---|---|
  | 1 | `loop.py` `_assistant_message` | An empty call id is echoed as is, while its tool message gets `missing_id_0`, so the two do not match | Loop 2 |
  | 2 | `executor.py` `parse_arguments`, `loop.py` `_echo_arguments` | Deeply nested JSON arguments raise `RecursionError` and crash the conversation | Loop 3 |
  | 3 | `loop.py` `_echo_arguments` | Arguments containing `NaN` are echoed to the API, which is invalid JSON | Loop 3 |
  | 4 | `tools/calculator.py` | `0 ** -1` raises `ZeroDivisionError`, not `ToolError`; `1e999` returns infinity | Loop 3 |
  | 5 | `tools/currency.py` | Exact half-cents can round down (119.89 AUD gives 78.87 USD, not 78.88); huge amounts raise `InvalidOperation` | Loop 3 |
  | 6 | `config.py` `Settings.from_env` | `GROQ_MODEL` in `.env` is ignored, although `.env.example` offers it there | Loop 4 |

- **What we did NOT do:** change any code in this iteration. Three risks are documented and not fixed: timed-out threads keep running, queued calls use up their timeout while waiting ([02](decisions/02-parallel-execution.md)), and the default model is no longer available to most Groq accounts ([04](decisions/04-retries-and-timeouts.md)).
- **Evidence:** `git status` clean on `main` at `e2babb1`; repo email is GitHub's no-reply address; `pytest` reported "no tests ran".
- **Decision record:** [index](decisions/README.md)
- Commit: "docs: start build log with baseline audit"

## Loop 1: schema generation

- **What we did:** added `tests/unit/test_schema.py`, covering `function_to_tool`, `ToolSpec.to_groq`, `_parse_docstring`, `_clean_schema` and `ToolRegistry`. Updated record 01 for Groq.
- **What we did NOT do:** change `schema.py` or `registry.py`, because no bug was found. Nested Pydantic models as parameters are not tested, because no tool uses them.
- **Evidence:** 9 passed on the first run. Against a deliberately broken copy, 2 of the 9 failed.
- **Decision record:** [01](decisions/01-schema-generation.md)
- Commit: "test(schema): add unit tests and log 01-schema-generation"

## Loop 2: parallel execution

- **What we did:** added `tests/unit/test_executor.py` (calls overlap, order, ids) and `tests/unit/test_loop.py` (message assembly). Fixed `_assistant_message` in `toolcall/loop.py` so a call with an empty id keeps the same id as its reply (defect 1).
- **What we did NOT do:** fix queued calls using up their timeout, which needs more than 8 calls in one turn and a larger change. Timeouts are tested in loop 4.
- **Evidence:** red: 1 failed, 7 passed. Green: 8 passed. Full suite: 17 passed.
- **Decision record:** [02](decisions/02-parallel-execution.md)
- Commit: "test(executor): cover parallel calls and fix mismatched ids for calls without one"

## Loop 3: error handling and tools

- **What we did:** added `tests/unit/test_calculator.py`, `test_tools.py` and `test_errors.py`, and extended `test_loop.py`. Fixed defects 2 to 5 in `parse_arguments` (`executor.py`), `_echo_arguments` (`loop.py`), `_eval_node` and `_safe_pow` (`tools/calculator.py`), and `convert_currency` (`tools/currency.py`).
- **What we did NOT do:** hide the text of unexpected exceptions from the model. The first 200 characters still reach it, which helps it recover. The risk is noted in record 03.
- **Evidence:** red: 9 failed, 85 passed. Green: 94 passed. Full suite: 106 passed.
- **Decision record:** [03](decisions/03-error-handling.md)
- Commit: "fix(tools): keep bad arguments, calculator and currency failures as tool errors"

## Loop 4: retries and timeouts

- **What we did:** added `tests/unit/test_client_retry.py`, `test_timeouts.py` and `test_config.py`, and extended `test_loop.py` with `max_turns`, retry and API failure tests. Fixed `Settings.from_env` in `toolcall/config.py` so it reads `GROQ_MODEL` from `.env` (defect 6).
- **What we did NOT do:** change `DEFAULT_MODEL`, although Groq shut it down for free and developer accounts on 2026-08-16. That is the owner's decision. Timed-out threads still run until their function returns, because Python cannot stop them safely.
- **Evidence:** red: 1 failed, 45 passed. Green: 46 passed. Full suite: 142 passed. Against a deliberately broken copy, 5 retry and timeout tests failed.
- **Decision record:** [04](decisions/04-retries-and-timeouts.md)
- Commit: "fix(config): read GROQ_MODEL from .env and test retries, timeouts and turn limit"

## Loop 5: testing strategy and E2E runner

- **What we did:** added `tests/unit/test_network_block.py`, `tests/unit/test_e2e_runner.py`, `tests/e2e/cases.py` (`CASES`, 20 prompts) and `tests/e2e/run_e2e.py` (`main`, `run_case`, `check`, `print_report`).
- **What we did NOT do:** run the prompts against Groq, because live calls need approval. Dropped `--repeat N` and the JSON report from the original plan as unnecessary for now.
- **Evidence:** red: `test_e2e_runner.py` failed on the missing `tests.e2e` module. Green: 15 passed. Full suite: 157 passed. Without `RUN_E2E=1` the runner exits with code 2 and makes no calls. With the network blocker removed in a copy, its test failed.
- **Decision record:** [05](decisions/05-testing-strategy.md)
- Commit: "test(e2e): add gated 20-prompt runner and network block test"

## Iteration 6: repo essentials and final check

- **What we did:** added the root `README.md` and `LICENSE` (MIT). Updated `CLAUDE.md` for Groq, kept its decision-record rule, and added a rule to update this log. Rewrote the flow diagram and layout in `decisions/README.md` to match the code.
- **What we did NOT do:** change `DEFAULT_MODEL`, run live Groq calls, push, or open a pull request. All four need the owner's approval.
- **Evidence:** full suite: 157 passed with the network blocked. Every file and function named in the records' "Where it lives" tables was checked against the code by a script. The secret and personal data scan was clean on every commit before this one; this one is scanned when it is committed.
- **Decision record:** [index](decisions/README.md)
- Commit: "docs: add README and MIT license, sync docs with the Groq code"

## Iteration 7: default model

- **What we did:** changed `DEFAULT_MODEL` in `toolcall/config.py` from `llama-3.3-70b-versatile` to `qwen/qwen3.8-27b`, with the owner's approval. Groq shut the old model down for free and developer accounts on 2026-08-16. Updated `.env.example`, `README.md` and record 04.
- **What we did NOT do:** call the new model, because live calls are not approved yet. Its status and parallel tool support come from Groq's documentation on 2026-12-25. No reasoning options were added to the request: Groq documents that this model returns no reasoning tokens by default.
- **Evidence:** red: `test_default_model_without_an_override` failed on the old model. Green: 157 passed.
- **Decision record:** [04](decisions/04-retries-and-timeouts.md)
- Commit: "fix(config): switch default model to qwen/qwen3.8-27b"

## Iteration 8: execution policies

- **What we did:** added five opt-in options to `ToolRegistry.register()`: `concurrency`, `sync_group`, `cache`, `max_calls` and `requires_approval`. Replaced the wait loop in `toolcall/executor.py` with a small scheduler, added `RunState` for memory between turns, and added `approval_handler` to `run_conversation()`. Existing tools stay parallel.
- **Behaviour change:** a tool's timeout now holds even when an earlier call in the same turn is slower. Before, such a call could overrun its timeout and still count as a success.
- **What we did NOT do:** run the live E2E suite, because no `GROQ_API_KEY` is set. No new dependency, no cache that outlives a run, no async approval handler.
- **Evidence:** red: 5 registration tests, then 5 scheduling tests, then 15 cache, limit and approval tests failed before their code existed. The timeout test failed on the old executor. The two cache key edge cases were written together with their fix and proved by removing it. Eight deliberate faults in a scratch copy were all caught. Green: 192 passed with the network blocked.
- **Decision records:** [06](decisions/06-execution-policies.md) (new), [02](decisions/02-parallel-execution.md), [04](decisions/04-retries-and-timeouts.md)
- Commit: "feat(executor): add per-tool execution policies"

## Iteration 9: first live run and failure details

- **Live result:** the owner approved one run of the 20 prompts against `qwen/qwen3.8-27b`, on `main` at `70b41fa`. It took 5m15s and **19 of 20 passed**.

  | Category | Passed |
  |---|---|
  | single | 4 of 4 |
  | parallel | 4 of 4 |
  | error | 4 of 5 |
  | chained | 4 of 4 |
  | no-tool | 3 of 3 |

- **The failure:** `error-negative-root` called `square_root` once, as expected, but the tool returned no error. Offline, `square_root(-16)` does return an error, so the model may have sent a non-negative number. **This is not confirmed**, because the runner did not record arguments.
- **Rate limits:** Groq rate-limited most requests from the fourth prompt on. Every one recovered on its first retry, after 6 to 10 seconds. The average latency of 15.43 s per prompt includes those waits.
- **What we did:** a failed case now prints each tool call's arguments, error flag and output, plus the number of retries and the time spent waiting. Only `tests/e2e/run_e2e.py` changed; `toolcall/` did not.
- **What we did NOT do:** a second live run, so the new output has only been tested offline. The 20 prompts do not use the execution policies from iteration 8, so those remain untested against a real model.
- **Evidence:** red: 3 of the 4 new tests failed before the code existed. The fourth guards that a passed case prints no details, and passed from the start. Green: 196 passed with the network blocked.
- **Decision record:** [05](decisions/05-testing-strategy.md)
- Commit: "test(e2e): show tool arguments and retry waits for failed cases"

## Iteration 10: trace and replay

- **What we did:** added `toolcall/trace.py`. `record_conversation()` returns a trace next to the normal result, `save_trace()` and `load_trace()` handle the JSON file, and `replay()` runs a trace offline and reports drift. The loop and the executor did not change.
- **What we did NOT do:** record a live Groq conversation, add a dependency, or connect tracing to the E2E runner. Adapters for other providers are left for a separate change.
- **Evidence:** red: `tests/unit/test_trace.py` failed on the missing module. Green: 223 passed with the network blocked, 27 of them new. Of 11 deliberate faults in a scratch copy, 3 survived at first. The tests were tightened until all 11 were caught.
- **Decision record:** [07](decisions/07-trace-and-replay.md)
- Commit: "feat(trace): record conversations and replay them offline"

## Iteration 11: second live run and a lower output limit

- **Live result:** the owner approved a second run of the 20 prompts against `qwen/qwen3.8-27b`, on `main` at `e49d189`. It took 4m39s and **17 of 20 passed**.

  | Failed case | What the report showed |
  |---|---|
  | `error-negative-root` | The model sent `{"x":16}` instead of `-16`, so `square_root` correctly returned 4.0. This is a model mistake, not a bug in Latch. |
  | `single-currency` | `429` "Request too large" until all 5 retries ran out, on turn 1 |
  | `parallel-weather` | The same `429`, on turn 2, after both tool calls had succeeded |

- **Cause of the 429s:** Groq reported a limit of 1,000 output tokens per minute and a request for 1,024, which was our default `max_completion_tokens`. Other requests with the same setting were accepted, so the limit is not enforced on every request.
- **What we did:** lowered the default from 1024 to 512. It can still be set through `Settings`. Updated the status in `README.md`.
- **What we did NOT do:** run the prompts again, so **512 is not verified live**. The case `error-negative-root` is unchanged, because it reports a real model mistake. The first run did not record arguments, so its failure is only likely to have the same cause.
- **Evidence:** red: `test_output_token_limit_is_sent_and_can_be_overridden` failed on 1024 for the default; the override case passed from the start. Green: 225 passed with the network blocked.
- **Decision records:** [04](decisions/04-retries-and-timeouts.md), [05](decisions/05-testing-strategy.md)
- Commit: "fix(config): lower the default output limit to 512 tokens"

## Iteration 12: offline CI

- **What we did:** added `.github/workflows/ci.yml`. On pull requests and pushes to `main` it runs `python -m pytest`, `ruff check .` and `pyright toolcall tests/e2e` on Python 3.11, the oldest version we support. It has read-only access to the repo, uses no secrets and never starts the live E2E runner.
- **First GitHub run (`52007559375`):** all 225 tests passed on Linux with Python 3.11.18, but lint failed with 17 errors. The workflow had installed the newest `ruff` (0.17.8), while the local version is 0.15.10. The type check was skipped.
- **Fix:** the workflow now pins `ruff==0.15.10` and `pyright==1.1.414`, the versions that pass locally. Both pinned runs passed on Linux with Python 3.11.18, with 225 tests and no `ruff` or `pyright` errors: `52008071582` on PR #6 and `52009772781` on `main`.
- **Follow-up:** the checkout step now sets `persist-credentials: false`, so later steps cannot read the checkout token. CodeRabbit suggested this on PR #6. It passed on GitHub in runs `52011560614` (PR #7) and `52011927735` (`main`), with 225 tests and no `ruff` or `pyright` errors.
- **What we did NOT do:** adopt the rules `ruff` 0.17.8 reports, or add either checker to the project dependencies. `pyright` skips `tests/unit`, which has 18 existing type errors.
- **Evidence:** the same three checks pass locally on Python 3.13: 225 tests with the network blocked, and no `ruff` or `pyright` errors.
- **Decision record:** [05](decisions/05-testing-strategy.md) (unchanged; CI runs the existing checks)
- Commits: "ci: run offline tests, lint and type checks", "ci: pin ruff and pyright versions", "ci: disable checkout credential persistence and sync build log"

## Iteration 13: third and fourth live runs

Both runs used `qwen/qwen3.8-27b` with the 512-token output limit. Neither finished all 20 prompts.

- **Run 3 (from prior session notes; raw output not saved):** 11 of 20 passed. The daily request quota ran out and blocked 8 cases before they reached the model. The ninth failure was `error-negative-root`. The notes list no "Request too large" errors and no truncated answers.
- **Run 4 (on `5b450fe`):** 16 of 20 cases finished, and **15 of those passed**. The machine ran low on memory and the run was stopped during case 17, `chained-three-steps`. It was not restarted, because only one run was approved.

  | Question | Run 4 |
  |---|---|
  | `single-currency` and `parallel-weather`, which failed in run 2 | Both passed |
  | `429` "Request too large" | None |
  | Daily quota error | None |
  | Truncated answers | None in the 15 passed cases |
  | `error-negative-root` | Failed again. Its arguments are unknown, because the report prints at the end of a run |
  | Not finished | `chained-three-steps`, `none-greeting`, `none-knowledge`, `none-writing` |

- **New finding:** rate limits still slow every run. The two `429` messages we kept named a different limit, 7,000 *input* tokens per minute. The run made 32 rate-limit retries and every finished case recovered. Lowering the output limit does not help with this one.
- **What this shows:** 512 cleared the error it was meant to fix in every case that ran. A complete 20-prompt run is still missing. The total runtime is not reported, because the interrupted run has no reliable figure.
- **What we did NOT do:** the live check of trace recording and execution policies, which was planned only if run 4 finished. Both remain untested against a real model. No code changed.
- **Decision records:** [04](decisions/04-retries-and-timeouts.md), [05](decisions/05-testing-strategy.md)
- Commit: "docs: record live runs 3 and 4 and the passing CI runs"

## Iteration 14: newer lint rules and full type checks

- **What we did:** moved CI from `ruff` 0.15.10 to 0.17.8 and fixed the 17 findings it reports. Fixed the 18 `pyright` errors in `tests/unit`, so CI now checks all of `toolcall` and `tests`.
- **Behaviour:** nothing in `toolcall/` should act differently. The changes there are import locations, two comments, one type annotation without quotes, two nested `if`s joined into one, and `Decimal(1)` in place of `Decimal("1")`.
- **What we did NOT do:** silence any finding with `noqa` or `type: ignore`, or add either checker to the project dependencies.
- **Evidence:** 225 passed with the network blocked, and no `ruff` 0.17.8 or `pyright` 1.1.414 errors, all locally. The new CI settings then passed on GitHub in run `52098708485` (PR #9), with `ruff` 0.17.8 and `pyright` checking the unit tests too.
- **Decision record:** [05](decisions/05-testing-strategy.md) (unchanged)
- Commit: "chore: adopt ruff 0.17.8 and type-check the unit tests"

## Iteration 15: provider adapters

- **What we did:** added `toolcall/providers.py`, with adapters that let an OpenAI or Anthropic client run the same loop. They also work with trace recording and replay. The loop and the retry code each gained one check for the new `ProviderError`; Groq requests and responses did not change.
- **What we did NOT do:** call OpenAI or Anthropic, or install their SDKs. **Both adapters are tested with offline fakes only.** No dependency was added.
- **Evidence:** red: `tests/unit/test_providers.py` failed on the missing module. Green: 269 passed with the network blocked, 44 of them new, and no `ruff` or `pyright` errors. All 20 deliberate faults in scratch copies were caught.
- **Decision record:** [08](decisions/08-provider-adapters.md)
- Commit: "feat(providers): add OpenAI and Anthropic adapters"

## Iteration 16: provider adapter review and fifth live run

- **Live run 5 was blocked, so neither adapter has been verified live.**

  | Provider | Result |
  |---|---|
  | OpenAI | Not run: `OPENAI_API_KEY` is missing |
  | Anthropic | One request, rejected with `400` "Your credit balance is too low". The adapter reported it as `api_error`. No model answered |

- **What we did:** reviewed the adapters from iteration 15 and fixed what we found.
  - `Settings.request_timeout_s` is now sent with every request, **including to Groq**, and replaces a timeout set on the client. Clients from `make_client()` already used the same setting.
  - `OpenAIAdapter` takes optional `reasoning_effort` and `parallel_tool_calls`, and sends each only when it is set. Before, `parallel_tool_calls` was always sent with tools.
  - A cut-off OpenAI tool call no longer runs, and an OpenAI refusal is now `api_error` instead of an empty `ok`.
  - For Anthropic, `developer` messages join the system prompt. Empty tool arguments in a history and large output limits no longer raise an exception.
- **What we did NOT do:** support OpenAI's Responses API, which GPT-6 Astra and GPT-6.1 Sol need for tool calls, or choose `reasoning_effort` from the model name. No dependency was added.
- **Evidence:** red: 14 tests failed before the fixes. Green: 280 passed with the network blocked, and no `ruff` 0.17.8 or `pyright` 1.1.414 errors. All 11 deliberate faults in scratch copies were caught, including sending `temperature` to OpenAI with tools, which the old tests missed. A scratch script also ran both adapters through the real SDKs (`openai` 2.37.0, `anthropic` 2.25.0) with mocked HTTP responses. It is not in the repo, so CI does not repeat it.
- **Decision records:** [08](decisions/08-provider-adapters.md), [04](decisions/04-retries-and-timeouts.md)
- Commit: "fix(providers): correct timeouts, cut-off calls, refusals and optional parameters"

## Iteration 17: per-case live output and sixth live run

- **What we did:** the E2E runner now prints and flushes each case as it finishes, so a killed run keeps its results. An interrupted run still prints a summary. Each case also shows its parallel calls, retries and `429` messages, with the organization id hidden. Only `tests/e2e/run_e2e.py` and its unit tests changed; `toolcall/` did not.
- **Live result:** one run of the 20 prompts against `qwen/qwen3.8-27b` took 321 s. **All 20 finished without crashing, and 18 passed their checks.** It is the first complete run with the 512-token output limit.

  | Question | Run 6 |
  |---|---|
  | Tools called | 5 of 5 |
  | Parallel cases | 4 of 4 passed, with 2, 3, 2 and 3 calls in one turn |
  | Error cases | 4 of 5 passed |
  | Rate-limit retries | 36, all naming the limit of 7,000 input tokens per minute; every one recovered |
  | `429` "Request too large" | None |
  | Truncated answers | None |

- **The two failures were model mistakes, not bugs in Latch:**
  - `single-weather`: the model sent `巴黎` (Paris), got a safe error, then retried with `Paris`. The case expects one call and no error.
  - `error-negative-root`: the model sent `{"x": 16}` instead of `-16`, so `square_root` correctly returned 4.0 with `is_error=False`. The arguments in run 4 were not logged, so the cause of that failure stays unknown.
- **Fixed after the live run:** `printable()` escapes non-ASCII text in the call details, because a Windows cp1252 pipe cannot print it and the runner would crash. The live run had forced UTF-8 output, so **this fix is tested offline only**.
- **What we did NOT do:** run the prompts again, or change any case. No prompt covers wrong types, missing fields, malformed JSON or unknown tools, so **those were verified offline only**.
- **Evidence:** red: each of the 6 new tests failed before its code existed. Green: 286 passed with the network blocked, and no `ruff` 0.17.8 or `pyright` 1.1.414 errors. A scratch script, not in the repo, also ran all 20 prompts offline with 8 bad calls added to each: no crashes, and every bad call returned an error to the model.
- **Decision record:** [05](decisions/05-testing-strategy.md) (updated in a follow-up change)
- Commit: "test(e2e): print each case as it finishes"

# Decision Records

This folder records every architectural and logic decision in Latch, a Groq tool-calling layer: what was decided, why, what we rejected, and where the code lives.

> **Status of the codebase:** every record below is implemented and **Accepted**. The first drafts targeted the Anthropic API; that design is **Superseded**, and section 5 of each record says what changed. The [build log](../BUILD_LOG.md) has the evidence for each step.

## Index

| # | Decision | Status | One-line summary |
|---|----------|--------|------------------|
| 01 | [Schema generation](01-schema-generation.md) | Accepted | Build tool schemas from type hints and docstrings via `pydantic.create_model`. The same model validates the arguments. |
| 02 | [Parallel execution](02-parallel-execution.md) | Accepted | Run every tool call in a turn concurrently and send back one `role: tool` message per call, in order. |
| 03 | [Error handling](03-error-handling.md) | Accepted | Every tool-level failure becomes a `role: tool` message containing `{"error": ...}`. The loop never raises because of model output. |
| 04 | [Retries and timeouts](04-retries-and-timeouts.md) | Accepted | Exponential backoff with jitter on 429/5xx, per-tool timeouts, a batch deadline, and a max-turn guard. |
| 05 | [Testing strategy](05-testing-strategy.md) | Accepted | A pytest unit suite with zero network calls, plus a 20-prompt E2E runner that reports pass/fail, latency and turns. |
| 06 | [Execution policies](06-execution-policies.md) | Accepted | Opt-in per-tool rules: run alone, run in a group's order, reuse results, cap calls, require approval. |
| 07 | [Trace and replay](07-trace-and-replay.md) | Accepted | Opt-in JSON recording of a conversation, and an offline replay that reports what changed. |
| 08 | [Provider adapters](08-provider-adapters.md) | Accepted | Wrap an OpenAI or Anthropic client so that it looks like a Groq client to the loop. Tested offline only, including with the real SDKs over mocked HTTP. |

## Overall flow

```
user prompt
   │
   ▼
run_conversation()  ── turn counter ── max_turns hit? ──► status="max_turns"
   │
   ▼
call_with_backoff(client.chat.completions.create, ...)      [04]
   │   client: Groq, or an adapter around OpenAI or Anthropic [08]
   │   429/5xx/connection → sleep(backoff+jitter) → retry (capped)
   │   each request limited to request_timeout_s
   │   refusal reported by an adapter ──────────────────────► status="api_error" [08]
   │   retries exhausted or other 4xx ──────────────────────► status="api_error"
   ▼
response.choices[0]
   ├─ no tool_calls, finish_reason "length" ────────────────► status="truncated"
   ├─ no tool_calls ────────────────────────────────────────► status="ok", final text
   └─ tool_calls
         │
         ▼
   execute_tool_calls(tool_calls, registry)                  [02]
         │  for each call:
         │    lookup tool ── unknown? ──► error              [03]
         │    parse JSON arguments ── bad? ──► error         [03]
         │    validate via Pydantic model ── fail ──► error  [01][03]
         │    requires_approval ── not approved? ──► error   [06]
         │  valid calls, concurrently unless a policy makes one wait: [06]
         │    cached result? ──► reuse it, do not run        [06]
         │    max_calls reached? ──► error                   [06]
         │    run with timeout ── timeout/exception ──► error [03][04]
         │    still waiting at the batch deadline ──► error  [06]
         ▼
   one role:tool message per call (same order and ids as tool_calls)
         │
         └──► append to messages, loop
```

Recording and replay wrap this flow without changing it [07]:

```
record_conversation() ── run_conversation() with the real client ──► result + Trace ──► save_trace()
load_trace() ──► replay() ── run_conversation() with recorded responses ──► ReplayReport (drift, skipped)
```

## Layout

```
Latch/
├── toolcall/
│   ├── schema.py      # 01  function → tool schema + Pydantic model
│   ├── registry.py    # 01  ToolRegistry, ToolSpec (incl. timeout_s, policies)
│   ├── executor.py    # 02/06  scheduling, per-call checks, RunState
│   ├── errors.py      # 03/08  ToolError, ProviderError, error formatting
│   ├── client.py      # 04  call_with_backoff, make_client
│   ├── loop.py        # 02/03/04/06  run_conversation, ConversationResult
│   ├── trace.py       # 07  record_conversation, save_trace, load_trace, replay
│   ├── providers.py   # 08  GroqAdapter, OpenAIAdapter, AnthropicAdapter
│   ├── config.py      # 04  Settings (timeouts, retries, max_turns, model)
│   └── tools/         # weather, calculator, currency, stocks, math_tools
├── tests/
│   ├── conftest.py    # 05  network block
│   ├── fakes.py       # 05  FakeClient
│   ├── unit/
│   └── e2e/           # 05  cases.py, run_e2e.py
└── docs/decisions/    # this folder
```

## How to add or change a record

1. A change to major logic (a new module, a changed control flow, a new failure mode, a new dependency, a reversed decision) needs a record **in the same change**.
2. For a new decision, create `NN-short-name.md` with the next number. If you reverse a decision, don't rewrite history: set the old record to `Superseded by NN` and write a new one.
3. Every record uses these sections, in order:
   - **Status**: Proposed / Accepted / Superseded by NN
   - **1. What it is**: plain English, runtime behaviour
   - **2. Why we chose this approach**: concrete engineering reasons
   - **3. Tradeoffs / Alternatives skipped**: what we rejected, and why
   - **4. Where it lives**: exact file paths and function names
   - **5. Superseded design**: what an earlier version said, if anything changed
   - **6. Step-by-Step Implementation Log**: choices made, bugs caught, shortcuts rejected
4. Add the record to the index table above, and update the flow diagram if the runtime path changed.
5. Add an entry to the [build log](../BUILD_LOG.md).

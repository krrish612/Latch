# Decision Records

This folder records every architectural and logic decision in the Claude tool-calling layer: what was decided, why, what we rejected, and where the code lives.

> **Status of the codebase:** no implementation exists yet. Every record below is **Proposed**. The "Where it lives" paths are the *planned* layout. When code lands, update the paths to match reality and change the status to **Accepted**.

> **Implementation check in progress.** Each record is being tested against the Groq code and marked Accepted in turn. Progress is in the [build log](../BUILD_LOG.md).

## Index

| # | Decision | Status | One-line summary |
|---|----------|--------|------------------|
| 01 | [Schema generation](01-schema-generation.md) | Accepted | Build tool schemas from type hints and docstrings via `pydantic.create_model`. The same model validates the arguments. |
| 02 | [Parallel execution](02-parallel-execution.md) | Accepted | Run every tool call in a turn concurrently and send back one `role: tool` message per call, in order. |
| 03 | [Error handling](03-error-handling.md) | Accepted | Every tool-level failure becomes a `role: tool` message containing `{"error": ...}`. The loop never raises because of model output. |
| 04 | [Retries and timeouts](04-retries-and-timeouts.md) | Accepted | Exponential backoff with jitter on 429/5xx, per-tool timeouts, a batch deadline, and a max-turn guard. |
| 05 | [Testing strategy](05-testing-strategy.md) | Accepted | A pytest unit suite with zero network calls, plus a 20-prompt E2E runner that reports pass/fail, latency and turns. |

## Overall flow

```
user prompt
   │
   ▼
run_conversation()  ── turn counter ── max_turns hit? ──► return status="max_turns"
   │
   ▼
call_with_backoff(messages, tools=registry.schemas())       [04]
   │   429/529/5xx → sleep(backoff+jitter) → retry (capped)
   ▼
response.stop_reason
   ├─ "end_turn" / "stop_sequence" ─────────────────────────► return final text
   ├─ "max_tokens" ──────────────────────────────────────────► return status="truncated"
   └─ "tool_use"
         │
         ▼
   execute_tool_uses(tool_use_blocks)                         [02]
         │  for each block, concurrently:
         │    lookup tool ── unknown? ──► error result        [03]
         │    input is dict? ── no ──► error result           [03]
         │    validate via Pydantic model ── fail ──► error   [01][03]
         │    run with timeout ── timeout/exception ──► error [03][04]
         ▼
   one user message: [tool_result × N]  (same order and IDs as the tool_use blocks)
         │
         └──► append to messages, loop
```

## Planned layout

```
Latch/
├── toolcall/
│   ├── schema.py      # 01  function → tool schema + Pydantic model
│   ├── registry.py    # 01  ToolRegistry, ToolSpec (incl. timeout_s)
│   ├── executor.py    # 02  parallel execution, per-call checks
│   ├── errors.py      # 03  ToolError, error result builders
│   ├── client.py      # 04  call_with_backoff, make_client
│   ├── loop.py        # 02/03/04  run_conversation, ConversationResult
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
4. Add the record to the index table above, and update the flow diagram if the runtime path changed.

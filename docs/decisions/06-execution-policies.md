# 06 — Execution policies

**Status:** Accepted

## 1. What it is

Options on `ToolRegistry.register()` that change how one tool is run. The defaults keep the parallel behaviour of [02](02-parallel-execution.md). Policies are never sent to the model.

| Option | Default | Behaviour |
|---|---|---|
| `concurrency` | `"parallel"` | `"exclusive"` runs alone. It waits for every call in flight, and later calls wait for it. |
| `sync_group` | `None` | Calls in the same group run one at a time, in call order. Other groups and ungrouped tools are not held up. |
| `cache` | `False` | An identical call in the same run reuses the earlier result. Only successful results are stored. |
| `max_calls` | `None` | The tool runs at most this many times per run. Further calls get an error that tells the model to stop. |
| `requires_approval` | `False` | The call runs only if `approval_handler(name, args)` returns `True`. |

A "run" is one `run_conversation()` call, which creates one `RunState` and uses it for every turn. Code that calls `execute_tool_calls()` directly gets a fresh state each time unless it passes `state=`.

**Scheduling.** Two calls conflict if either is exclusive, if they share a sync group, or if they have the same cache key. A waiting call starts once nothing ahead of it, running or waiting, conflicts with it. Outcomes keep the original call order and ids.

**Order of checks for one call:** lookup and validation, approval, wait for conflicts, cache, call limit, run.

**What counts towards `max_calls`:** every start, including runs that fail or time out. Invalid, denied and cached calls do not count.

**Cache key:** the tool name plus sorted JSON of the *validated* arguments, so key order, omitted defaults and `1` versus `1.0` for a float make no difference.

## 2. Why we chose this approach

- **Some tools are not safe in parallel.** Two writes to the same record can interleave. The tool's author knows this, so the rule belongs at registration, not in the prompt.
- **One conflict rule covers three policies.** Exclusive calls, sync groups and cache deduplication are all "this call must wait for that one", so there is one place to get right.
- **A timed-out call still counts as running.** Its thread cannot be killed ([04](04-retries-and-timeouts.md)). Starting an exclusive call beside it would break the guarantee, so `RunState.running` tracks such calls, also across turns.
- **Approval fails closed.** A missing handler, an exception, or any value other than `True` denies the call. That includes the truthy coroutine that an `async` handler returns.
- **The handler gets a copy of the arguments**, so changing them after approval cannot change what runs.
- **Approval comes before the batch deadline starts**, so a person can take longer than 15 s to answer.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| A lock per group, taken inside the worker thread | Waiting calls would hold pool threads and use up their own timeout, and call order would not be guaranteed. |
| `functools.lru_cache` on the tool | Lives for the whole process, needs hashable arguments, and does not merge calls that are in flight. |
| A cache that outlives the run | Needs expiry and invalidation rules. Nobody has asked for it. |
| Using the raw argument string as the cache key | Misses equal calls with a different key order or spacing. |
| Raising an exception when the limit is reached | Ends the conversation. An error message lets the model answer with what it has. |
| `async` approval handlers | The layer is synchronous. |

**Known costs:**
- **A hung exclusive tool blocks the rest of the run.** Later calls wait until the batch deadline, then get a "was not started" error. This repeats each turn until the thread ends. A hung member of a sync group does the same to its group and to exclusive calls.
- **Waiting calls share one batch deadline** (15 s by default). A long chain of exclusive calls may not finish in one turn.
- **An approval holds up the whole turn.** No tool in the turn starts until every approval is answered.
- **Approval is asked for every call,** including one the cache then answers. If one turn has more approved calls than `max_calls` allows, the extra ones are approved and then refused.
- **A late success is cached.** If a cacheable call times out but its thread later succeeds, an identical later call gets that result.
- **Arguments that cannot be turned into JSON** run without the cache, and a warning is logged.
- Mark a tool `cache=True` only if repeating the call would give the same answer and has no side effects.

## 4. Where it lives

| Item | Location |
|---|---|
| Policy options and their checks | `toolcall/schema.py` → `ToolSpec`, `Concurrency`, `function_to_tool()`; `toolcall/registry.py` → `ToolRegistry.register()` |
| Conflict rule and scheduler | `toolcall/executor.py` → `_Job.conflicts_with()`, `_start_ready()`, `execute_tool_calls()` |
| Per-run memory, cache lookup and call limit | `toolcall/executor.py` → `RunState`, `RunState.result_without_running()` |
| Cache key | `toolcall/executor.py` → `_cache_key(spec, validated)` |
| Approval | `toolcall/executor.py` → `ApprovalHandler`, `_approved(job, handler)` |
| Wiring | `toolcall/loop.py` → `run_conversation(..., approval_handler=...)` |
| Tests | `tests/unit/test_policies.py`, `tests/unit/test_timeouts.py` |

## 5. Superseded design

None. This record extends [02](02-parallel-execution.md), which stays Accepted.

## 6. Step-by-Step Implementation Log

1. Added the options in three test-first steps: registration, scheduling, then cache, limit and approval.
2. **Weak test caught:** the first version of the "exclusive call beside a timed-out thread" test passed on the old code. It now compares the order of events, and it failed before the scheduler existed.
3. **Bug caught before it was written:** Pydantic's JSON mode turns `Infinity` into `null`, so two different calls would have shared a cache entry. The argument models now set `ser_json_inf_nan="constants"`.
4. **Bug caught before it was written:** a dict key with a lone surrogate makes the cache key raise. Such a call now runs without the cache instead of crashing the turn.
5. **Choice:** an unknown `concurrency` or a `max_calls` below 1 raises `ValueError` at registration. A typo must not silently mean "parallel".
6. **Checked by breaking the code:** eight deliberate faults in a scratch copy (for example: accept any truthy approval, forget timed-out threads, share no state between turns) each failed at least one test.
7. **Not done:** no live Groq call, so how a real model reacts to the limit and approval errors is untested.

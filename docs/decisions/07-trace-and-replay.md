# 07 — Trace and replay

**Status:** Accepted

## 1. What it is

An opt-in way to save one conversation as JSON and run it again without calling Groq.

- `record_conversation()` takes the arguments of `run_conversation()` and returns `(result, trace)`.
- `save_trace()` and `load_trace()` write and read the JSON file. A file that is not a valid trace raises `TraceError`, which names the wrong fields but never shows their values.
- `replay(trace, registry)` feeds the recorded model responses through the real loop, runs the current tools, and returns a `ReplayReport` with `drift`, `skipped` and `ok`.

**A trace holds:** the settings (including the model name), each tool's definition and execution policies, the starting messages, and the final status and text. For each turn it holds the model's response with its exact raw arguments, the retry waits, the approval decisions and every tool outcome.

**A trace never holds:** request headers, client options, environment variables, or the text of API errors. If the API key appears inside a message, an argument or an output, it is replaced with `[REDACTED]`.

**Drift** is any change in a tool's definition or policies, a call's `is_error` or output, the final status, or the final text.

## 2. Why we chose this approach

- **Live runs are slow, limited and vary.** A saved trace lets us repeat the same model output in milliseconds, for example after changing a tool or the executor.
- **No change to the loop.** `run_conversation()` already accepts a client, a sleep function and an approval handler. The recorder wraps those three, so people who do not record are unaffected.
- **Replay uses the real loop and executor,** not a second implementation that could disagree with them.
- **An old approval is not a new one.** A person approved that call once. Replay never runs a tool that needed approval then or needs it now, and lists those calls under `skipped`.
- **Raw arguments are kept as a string,** because malformed JSON is often what we want to study.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| A `recorder` argument on `run_conversation()` | Adds a branch to the core loop for something a wrapper can do. |
| Recording HTTP traffic (`vcrpy`) | Adds a dependency, captures auth headers, and is tied to the SDK's internals. See also [05](05-testing-strategy.md). |
| `Trace.model_dump_json()` for saving | It raises on lone surrogates, which a model can send. `json.dumps` handles them, and writes `Infinity` and `NaN` in the same form as [06](06-execution-policies.md). |
| Replaying recorded outputs without running any tool | Could not detect a change in a tool's output. |
| Blocking the network during replay | Would mean patching `socket` for the whole process, which can break the caller's other threads. |

**Known costs:**
- **Replay runs tools for real** unless they need approval. `replay()` itself makes no network call, but a tool might. Name such tools in `skip_tools`.
- **Traces are private data.** Prompts, arguments and tool outputs are stored in plain text. Only the Groq key is recognised, and only if it is at least 8 characters long. Other secrets in a conversation are kept.
- **Tools that depend on time, randomness or outside data always drift.** So can a call that ran close to its timeout.
- Replay does not repeat retry waits, and does not compare durations.
- A newly registered tool is not reported, because the trace cannot know about it.
- `Infinity` and `NaN` are not standard JSON, so some other tools may refuse a file that contains them.
- An exception that `run_conversation()` does not handle, such as `KeyboardInterrupt`, loses the trace.

## 4. Where it lives

| Item | Location |
|---|---|
| Trace format, version 1 | `toolcall/trace.py` → `Trace`, `TraceTurn`, `TraceResponse`, `TraceCall`, `TraceTool` |
| Recording and key removal | `toolcall/trace.py` → `record_conversation()`, `_build_trace(data, client)` |
| Files | `toolcall/trace.py` → `save_trace(trace, path)`, `load_trace(path)`, `TraceError` |
| Replay | `toolcall/trace.py` → `replay(trace, registry, *, skip_tools)`, `ReplayReport`, `_without_running()` |
| Comparison | `toolcall/trace.py` → `_tool_drift()`, `_call_drift()` |
| Tests | `tests/unit/test_trace.py` |

## 5. Superseded design

None.

## 6. Step-by-Step Implementation Log

1. Wrote `tests/unit/test_trace.py` first. It failed on the missing module, then passed once `toolcall/trace.py` existed.
2. **Checked by breaking the code:** because the tests first failed only on the import, 11 deliberate faults were made in a scratch copy, such as not removing the key or running an approved tool. Three survived at first, because of gaps in the tests: overlapping fake keys, a loose check on skipped calls, and no case where a tool starts to need approval. The tests were tightened, and now each fault fails at least one.
3. **Choice:** the API error text is left out of the trace, because Groq puts the organisation id in it.
4. **Choice:** approval decisions are recorded, so that a denied call is denied again on replay and still does not count towards `max_calls`.
5. **Choice:** an unknown name in `skip_tools` raises `ValueError`. A typo there would run a tool the caller meant to skip.
6. **Not done:** no live Groq conversation has been recorded yet.

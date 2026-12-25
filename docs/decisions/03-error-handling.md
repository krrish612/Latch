# 03 — Error handling

**Status:** Proposed

## 1. What it is

The rule: **nothing the model sends can crash the process.** Every tool-level failure becomes a normal `tool_result` with `is_error: true` and a short, actionable message. Claude reads it and can correct itself (retry with fixed arguments, pick another tool, or explain the problem to the user).

`_run_one(block)` checks in this order and stops at the first failure:

| # | Check | Failure result content (example) |
|---|---|---|
| 1 | Tool name is in the registry | `Unknown tool 'get_wether'. Available: get_weather, calculator, ...` |
| 2 | `block.input` is a `dict` | `Tool input must be a JSON object, got list.` |
| 3 | Pydantic model validates the input | `Invalid arguments: amount: Input should be a valid number; to_currency: Field required` |
| 4 | Function runs without raising | `square_root failed: cannot take the square root of a negative number (-4).` |
| 5 | Function finishes within its timeout | `get_stock_price timed out after 5.0s.` |
| 6 | Return value can be serialised | `Tool returned a non-serialisable value.` |

Success results are serialised (`json.dumps` for dicts and lists, `str` otherwise) and sent with `is_error: false`.

Domain errors are raised by tools as a small `ToolError(message)`. Its message is passed to the model word for word. Any other exception is caught, logged with a traceback server-side, and sent to the model as `"<tool> failed: <ExceptionType>: <message>"`, cut to a safe length.

**Loop-level outcomes** are not exceptions either. `run_conversation()` returns a result object with a `status`: `"ok"`, `"max_turns"`, `"truncated"` (`stop_reason == "max_tokens"`), or `"api_error"` (retries exhausted, or a non-retryable 4xx). The caller decides what to do with it.

## 2. Why we chose this approach

- **Claude API contract.** `is_error: true` is the documented way to tell the model a tool call failed. The model sees it and usually recovers on its own in the next turn. Raising would lose that chance and leave the conversation without matching `tool_result` blocks.
- **Reliability.** Model output is untrusted input. Treating it like a request body at an API boundary (validate, reject cleanly) is the same discipline as any backend service.
- **Debuggability.** Messages name the tool, the field, and the expected shape, so the model (and a human reading the transcript) can see what went wrong without a stack trace.
- **Safety.** Tracebacks and internal paths stay in server logs and never reach the model or the end user.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| Let exceptions propagate (crash on bad args) | One bad model output kills the whole conversation, and the model never gets the chance to self-correct. |
| Silently drop failed tool calls | Breaks the `tool_use_id` matching rule (400 error), and the model has no idea why its call vanished. |
| Return `null` or empty content without `is_error` | The model may treat an empty result as a valid answer and hallucinate around it. |
| Send full tracebacks to the model | Leaks internals, wastes tokens, and doesn't help the model fix its arguments. |
| Raise on `max_turns` | Turns an expected guard into a crash. A status value is easier to test and handle. |

**Known costs:**
- A model could retry a permanently failing call over and over. The max-turn guard ([04](04-retries-and-timeouts.md)) bounds that.
- Catching broad `Exception` in `_run_one` can hide real bugs. We mitigate this by logging every unexpected exception with its traceback and by unit-testing each tool directly, outside the wrapper.
- `BaseException` subclasses (`KeyboardInterrupt`, `SystemExit`) are deliberately **not** caught.

**Calculator safety (related decision):** `calculator` evaluates expressions by walking a whitelisted `ast` tree (numbers, `+ - * / // % **`, unary minus, parentheses). `eval`/`exec` are never used. Exponents and result magnitude are capped, so input like `9**9**9` can't exhaust the CPU or memory.

## 4. Where it lives (planned)

| Item | Location |
|---|---|
| Per-call checks | `toolcall/executor.py` → `_run_one(block, registry) -> dict` |
| Error result builder | `toolcall/errors.py` → `tool_error(tool_use_id, message) -> dict` |
| Domain error type | `toolcall/errors.py` → `class ToolError(Exception)` |
| Pydantic error formatting | `toolcall/errors.py` → `format_validation_error(exc) -> str` |
| Loop result type | `toolcall/loop.py` → `ConversationResult` (dataclass with `status`, `text`, `turns`, `messages`) |
| Safe calculator | `toolcall/tools/calculator.py` → `calculator(expression)`, `_eval_node(node)` |
| Tests | `tests/unit/test_errors.py` (one test per row of the table above), `tests/unit/test_calculator.py` |

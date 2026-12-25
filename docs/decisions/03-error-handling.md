# 03 — Error handling

**Status:** Accepted (Groq). The original Anthropic-specific design is **Superseded**; see section 5.

## 1. What it is

The rule: **nothing the model sends can crash the process.** Every tool-level failure becomes a normal `role: tool` message whose content is `{"error": "<short, actionable message>"}`. The Groq/OpenAI format has no `is_error` flag, so the `error` key is the signal; `ToolOutcome.is_error` records it on our side. The model reads it and can correct itself (retry with fixed arguments, pick another tool, or explain the problem to the user).

`execute_tool_calls` checks each call in this order and stops at the first failure:

| # | Check | Failure result content (example) |
|---|---|---|
| 1 | Tool name is in the registry | `Unknown tool 'get_wether'. Available tools: get_weather, calculator, ...` |
| 2 | `function.arguments` parses to a JSON object | `Arguments are not valid JSON (...)`, `Arguments are nested too deeply.` or `Arguments must be a JSON object, got list.` |
| 3 | Pydantic model validates the input | `Invalid arguments: amount: Input should be a valid number; to_currency: Field required` |
| 4 | Function runs without raising | `Cannot take the square root of a negative number (-4.0).` |
| 5 | Function finishes within its timeout | `get_stock_price timed out after 5.0s.` |
| 6 | Return value can be serialised | `Tool returned a non-serialisable value (object).` |

Success results are sent as they are if they are strings, and through `json.dumps` otherwise. Empty arguments count as `{}`. `NaN` and `Infinity` are rejected, because they are not valid JSON.

Domain errors are raised by tools as a small `ToolError(message)`. Its message is passed to the model word for word. Any other exception is caught, logged with a traceback server-side, and sent to the model as `"<tool> failed: <ExceptionType>: <message>"`, cut to a safe length.

**Loop-level outcomes** are not exceptions either. `run_conversation()` returns a result object with a `status`: `"ok"`, `"max_turns"`, `"truncated"` (`finish_reason == "length"`), or `"api_error"` (retries exhausted, or a non-retryable 4xx). The caller decides what to do with it.

## 2. Why we chose this approach

- **Recovery.** A model that sees the error can correct itself in the next turn. Raising would lose that chance and leave the conversation without matching `role: tool` messages.
- **Reliability.** Model output is untrusted input. Treating it like a request body at an API boundary (validate, reject cleanly) is the same discipline as any backend service.
- **Debuggability.** Messages name the tool, the field, and the expected shape, so the model (and a human reading the transcript) can see what went wrong without a stack trace.
- **Safety.** Tracebacks stay in server logs. The message of an unexpected exception does reach the model (cut to 200 characters), so tools that handle sensitive data should raise `ToolError` with a safe message.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| Let exceptions propagate (crash on bad args) | One bad model output kills the whole conversation, and the model never gets the chance to self-correct. |
| Silently drop failed tool calls | Breaks the `tool_call_id` matching rule, and the model has no idea why its call vanished. |
| Return `null` or empty content | The model may treat an empty result as a valid answer and hallucinate around it. |
| Send full tracebacks to the model | Leaks internals, wastes tokens, and doesn't help the model fix its arguments. |
| Raise on `max_turns` | Turns an expected guard into a crash. A status value is easier to test and handle. |

**Known costs:**
- A model could retry a permanently failing call over and over. The max-turn guard ([04](04-retries-and-timeouts.md)) bounds that.
- Catching broad `Exception` in `_run` can hide real bugs. We mitigate this by logging every unexpected exception with its traceback and by unit-testing each tool directly, outside the wrapper.
- `BaseException` subclasses (`KeyboardInterrupt`, `SystemExit`) are deliberately **not** caught.

**Calculator safety (related decision):** `calculator` evaluates expressions by walking a whitelisted `ast` tree (numbers, `+ - * / // % **`, unary minus, parentheses). `eval`/`exec` are never used. Exponents and result magnitude are capped, so input like `9**9**9` can't exhaust the CPU or memory.

## 4. Where it lives

| Item | Location |
|---|---|
| Argument parsing | `toolcall/executor.py` → `parse_arguments(raw)` |
| Lookup and validation | `toolcall/executor.py` → `_prepare(call, registry)` |
| Exception containment | `toolcall/executor.py` → `_run(spec, kwargs)` |
| Error content builder | `toolcall/errors.py` → `error_content(message) -> str` |
| Domain error type | `toolcall/errors.py` → `ToolError` |
| Pydantic error formatting | `toolcall/errors.py` → `format_validation_error(exc) -> str` |
| Loop result type | `toolcall/loop.py` → `ConversationResult` |
| Safe calculator | `toolcall/tools/calculator.py` → `calculator(expression)`, `_eval_node(node)`, `_safe_pow(base, exp)` |
| Tests | `tests/unit/test_errors.py`, `tests/unit/test_calculator.py`, `tests/unit/test_loop.py` |

## 5. Superseded design

This record was first written for the Anthropic Messages API, before any code existed. The project moved to Groq before implementation, so the left column was never built.

| Original (**Superseded**) | Current (**Accepted**) |
|---|---|
| `is_error: true` on the `tool_result` | `{"error": "..."}` as the content of the `role: tool` message |
| `input` arrives as a parsed object | `arguments` arrives as a JSON string that may be malformed |
| `stop_reason` of `tool_use`, `end_turn` or `max_tokens` | Presence of `tool_calls`; `finish_reason == "length"` |

## 6. Step-by-Step Implementation Log

1. Wrote `tests/unit/test_calculator.py`, `test_tools.py` and `test_errors.py`, and added bad-argument tests to `test_loop.py`.
2. **Bug caught:** JSON nested thousands of levels deep raised `RecursionError` in `parse_arguments` and `_echo_arguments`, which crashed the conversation. **Fix:** `parse_arguments` turns it into a `ToolError`.
3. **Bug caught:** arguments containing `NaN` were rejected by the executor but still echoed to the API, where they are invalid JSON. **Fix:** `_echo_arguments` now reuses `parse_arguments`, so both apply the same rules.
4. **Bug caught:** `0 ** -1` escaped `calculator` as `ZeroDivisionError`, and `1e999` returned infinity. **Fix:** `_safe_pow` handles the first, and number literals now go through `_check_magnitude`.
5. **Bug caught:** `convert_currency` rounded the exchange rate before multiplying, so 119.89 AUD (exactly 78.875 USD) became 78.87. **Fix:** multiply first, then divide.
6. **Bug caught:** amounts around 1e27 and above raised `decimal.InvalidOperation`. **Fix:** a `ToolError` saying the amount is too large.
7. **Choice:** the calculator tests list 16 kinds of forbidden syntax, including attribute access, calls, lambdas and f-strings. No escape from the whitelist was found.
8. **Shortcut rejected:** catching `Exception` inside each tool. The executor already contains unexpected errors, and hiding them in the tools would hide bugs.

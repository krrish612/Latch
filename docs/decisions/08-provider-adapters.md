# 08 — Provider adapters

**Status:** Accepted

> **Only Groq has been used live.** The OpenAI and Anthropic adapters have been tested offline only: with fakes, and through the real SDKs (`openai` 2.37.0, `anthropic` 2.25.0) with mocked HTTP responses. A live check on 2026-12-27 was blocked ([build log](../BUILD_LOG.md), iteration 16).

## 1. What it is

A way to run the same loop against OpenAI or Anthropic. You build the SDK client, wrap it in an adapter, and pass it as `client`:

- `GroqAdapter` passes everything through. A plain Groq client still works without it.
- `OpenAIAdapter` uses the Chat Completions API.
- `AnthropicAdapter` uses the Messages API.

An adapter looks like a Groq client to the loop. `run_conversation()`, `record_conversation()` and `replay()` accept it with no new argument.

`OpenAIAdapter` has two options of its own, `reasoning_effort` and `parallel_tool_calls`. Each is sent only when you set it.

| | OpenAI | Anthropic |
|---|---|---|
| `system` and `developer` messages | Unchanged | Joined, in order, into the top-level `system` field |
| Tool definition | Unchanged | `name`, `description`, `input_schema` |
| Tool results | One `role: tool` message each | `tool_result` blocks, all in one user message |
| Failed tool | `{"error": ...}` content only | The same content, plus `is_error: true` |
| Output limit | `max_completion_tokens` | `max_tokens` |
| `status="truncated"` | `finish_reason: length` | `stop_reason: max_tokens` or `model_context_window_exceeded` |
| Cut-off tool call | Not run | Not run |
| Refusal | `message.refusal` becomes `status="api_error"` | `stop_reason: refusal` becomes `status="api_error"` |
| Parallel tool calls | Sent only if set on the adapter | Allowed |
| Request timeout | `Settings.request_timeout_s` | `Settings.request_timeout_s` |
| Temperature | Not sent | Not sent |

**Errors:** SDK exceptions become `ProviderError`, which says whether to retry. Connection errors, 408, 409, 429 and 5xx are retried, and `retry-after` is honoured ([04](04-retries-and-timeouts.md)). A 429 that means the account is out of credit is not retried, and neither is a response with `x-should-retry: false`. Any other exception is treated as a bug and raised.

## 2. Why we chose this approach

- **The loop already has a seam.** It uses one method, `client.chat.completions.create`. Trace recording wraps that same method ([07](07-trace-and-replay.md)), so an adapter there works with traces for free.
- **Groq users see no change.** The loop and the retry code each gained one check for `ProviderError`. The body of a Groq request did not change. The loop now also passes `request_timeout_s` with each request ([04](04-retries-and-timeouts.md)).
- **No new dependency.** The adapters never import an SDK. They read attributes and exception class names, which the two SDKs share.
- **Anthropic needs its own messages back unchanged.** Newer Claude models think by default, and the thinking blocks must be returned with the tool results. Our message format cannot hold them, so the adapter keeps the original content and sends it back.
- **A call cut off by the output limit never runs.** It could look complete but have missing arguments. For Anthropic, tools run only when the stop reason is `tool_use`. For OpenAI, they do not run when the finish reason is `length`.
- **You choose the OpenAI options; we do not guess from the model name.** Which models accept `reasoning_effort` and `parallel_tool_calls` keeps changing, and a list of names would go out of date.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| A `provider=` argument on `run_conversation()` | The loop, the recorder and replay would all need to handle it. |
| A new neutral message format | Would change what Groq users see in `result.messages` and in saved traces. |
| Depending on `openai` and `anthropic`, or on `litellm` | Large dependencies for people who only use Groq. |
| OpenAI's Responses API | A different format. Chat Completions is what Groq copies. The cost is that some newer models are not supported; see below. |
| Setting `reasoning_effort="none"` by model name | See section 2. |
| Raising `ValueError` for `developer` messages | They have the same purpose as `system` messages, so joining them loses nothing but their position. |
| Sending `temperature` | Current Claude models and OpenAI reasoning models reject our default of 0. |

**Known costs:**
- **GPT-5.4 to 5.6 need `OpenAIAdapter(client, reasoning_effort="none")` to call tools.** From GPT-5.4, Chat Completions [does not support tool calls](https://developers.openai.com/api/docs/guides/migrate-to-responses) with any other value. Those models then do not reason.
- **GPT-6 Astra and GPT-6.1 Sol are not supported yet.** The same guide says they need the Responses API for tool calls.
- **`Settings.temperature` has no effect** with OpenAI and Anthropic.
- **`Settings.model` must be set.** The default is a Groq model name.
- **512 output tokens is low for models that think,** because thinking counts towards the limit. Raise `max_completion_tokens` if answers come back as `truncated`.
- **Build the client with `max_retries=0`.** Otherwise the SDK's retries multiply with ours.
- **A timeout set on the client is ignored.** `Settings.request_timeout_s` (60 s) replaces it. Raise the setting for long answers.
- `AnthropicAdapter` keeps the content of every tool turn until it is dropped. In a long-lived process, make one adapter per conversation.
- If you continue a conversation with a new `AnthropicAdapter`, earlier thinking blocks are lost.
- A tool that succeeds but returns only an `error` key is marked `is_error` for Anthropic.
- An OpenAI answer stopped by `content_filter` is reported as `ok`, as it already is for Groq.
- Only text messages are translated for Anthropic, not images.

## 4. Where it lives

| Item | Location |
|---|---|
| Adapters | `toolcall/providers.py` → `GroqAdapter`, `OpenAIAdapter`, `AnthropicAdapter` |
| Shared interface | `toolcall/providers.py` → `ProviderAdapter`, `ChatRequest`, `ChatResponse` |
| Error type | `toolcall/errors.py` → `ProviderError` |
| Error classification | `toolcall/providers.py` → `_call()`, `_is_retryable()`; `toolcall/client.py` → `is_retryable()` |
| Loop | `toolcall/loop.py` → `run_conversation()` catches `ProviderError` |
| Tests | `tests/unit/test_providers.py` |

## 5. Superseded design

None. Records 01 to 05 mention an early Anthropic-only design that was never built. This is not a return to it: Groq stays the default.

## 6. Step-by-Step Implementation Log

1. Read the providers' current documentation first. Two findings changed the design: our default temperature would be rejected, and thinking blocks must be sent back.
2. Wrote all of `tests/unit/test_providers.py` before the code. It failed on the missing module, then all 44 tests passed.
3. **Checked by breaking the code:** the first failure was only an import error, so 20 deliberate faults were made in scratch copies, such as losing the thinking blocks or running a cut-off call. The tests caught all 20.
4. **Choice:** a refusal is an error. Anthropic returns it as a success, often with no text, which would look like an empty answer.
5. **Shortcut rejected:** treating every exception as an API error. A wrong argument would then be reported as an outage.
6. **Not done:** no call to OpenAI or Anthropic, and no test with their real SDKs.
7. **Later review:** running the adapters through the real SDKs with mocked HTTP responses found problems the fakes had missed.
   - `request_timeout_s` had no effect, so requests used the SDKs' 10-minute timeout.
   - A cut-off OpenAI call with no arguments ran with the tool's defaults.
   - `developer` messages were dropped for Anthropic.
   - A history with empty tool arguments, or a large output limit, raised an exception for Anthropic.
   - An OpenAI refusal looked like an empty answer.
   - `parallel_tool_calls` was always sent to OpenAI, although users report that some models reject it.
8. **One fix for two problems:** the Anthropic SDK refuses a large `max_tokens` only when no timeout is given. Sending `request_timeout_s` fixed both.
9. **Test gap closed:** sending `temperature` to OpenAI along with tools used to pass every test. It now fails. Each new behaviour was undone in a scratch copy, 11 faults in all, and the tests caught every one.

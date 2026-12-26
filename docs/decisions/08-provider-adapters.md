# 08 — Provider adapters

**Status:** Accepted

> **Only Groq has been used live.** The OpenAI and Anthropic adapters have only been tested offline, with fakes based on each provider's documentation on 2026-12-27.

## 1. What it is

A way to run the same loop against OpenAI or Anthropic. You build the SDK client, wrap it in an adapter, and pass it as `client`:

- `GroqAdapter` passes everything through. A plain Groq client still works without it.
- `OpenAIAdapter` uses the Chat Completions API.
- `AnthropicAdapter` uses the Messages API.

An adapter looks like a Groq client to the loop. `run_conversation()`, `record_conversation()` and `replay()` accept it with no new argument.

| | OpenAI | Anthropic |
|---|---|---|
| System prompt | A `system` message | The top-level `system` field |
| Tool definition | Unchanged | `name`, `description`, `input_schema` |
| Tool results | One `role: tool` message each | `tool_result` blocks, all in one user message |
| Failed tool | `{"error": ...}` content only | The same content, plus `is_error: true` |
| Output limit | `max_completion_tokens` | `max_tokens` |
| `status="truncated"` | `finish_reason: length` | `stop_reason: max_tokens` or `model_context_window_exceeded` |
| Temperature | Not sent | Not sent |

**Errors:** SDK exceptions become `ProviderError`, which says whether to retry. Connection errors, 408, 409, 429 and 5xx are retried, and `retry-after` is honoured ([04](04-retries-and-timeouts.md)). A 429 that means the account is out of credit is not retried, and neither is a response with `x-should-retry: false`. Any other exception is treated as a bug and raised.

## 2. Why we chose this approach

- **The loop already has a seam.** It uses one method, `client.chat.completions.create`. Trace recording wraps that same method ([07](07-trace-and-replay.md)), so an adapter there works with traces for free.
- **Groq users see no change.** The loop and the retry code each gained one check for `ProviderError`. Nothing in a Groq request or response changed.
- **No new dependency.** The adapters never import an SDK. They read attributes and exception class names, which the two SDKs share.
- **Anthropic needs its own messages back unchanged.** Newer Claude models think by default, and the thinking blocks must be returned with the tool results. Our message format cannot hold them, so the adapter keeps the original content and sends it back.
- **A call cut off by the output limit never runs.** With Anthropic it could look complete but have missing arguments, so tools run only when the stop reason is `tool_use`.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| A `provider=` argument on `run_conversation()` | The loop, the recorder and replay would all need to handle it. |
| A new neutral message format | Would change what Groq users see in `result.messages` and in saved traces. |
| Depending on `openai` and `anthropic`, or on `litellm` | Large dependencies for people who only use Groq. |
| OpenAI's Responses API | A different format. Chat Completions is what Groq copies. |
| Sending `temperature` | Current Claude models and OpenAI reasoning models reject our default of 0. |

**Known costs:**
- **`Settings.temperature` has no effect** with OpenAI and Anthropic.
- **`Settings.model` must be set.** The default is a Groq model name.
- **512 output tokens is low for models that think,** because thinking counts towards the limit. Raise `max_completion_tokens` if answers come back as `truncated`.
- **Build the client with `max_retries=0`.** Otherwise the SDK's retries multiply with ours.
- `AnthropicAdapter` keeps the content of every tool turn until it is dropped. In a long-lived process, make one adapter per conversation.
- If you continue a conversation with a new `AnthropicAdapter`, earlier thinking blocks are lost.
- A tool that succeeds but returns only an `error` key is marked `is_error` for Anthropic.
- An Anthropic refusal is reported as `status="api_error"`. An OpenAI answer stopped by `content_filter` is reported as `ok`, as it already is for Groq.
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

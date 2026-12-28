# Latch

[![CI](https://github.com/krrish612/Latch/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/krrish612/Latch/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A small Python layer that lets language models call your typed Python functions as tools. It uses the [Groq](https://groq.com) API by default, and has optional adapters for OpenAI and Anthropic that are tested offline only.

**Website:** [latch-site-xi.vercel.app](https://latch-site-xi.vercel.app) has a step-by-step setup guide for PowerShell, bash/zsh and CMD, and a trace demo.

- Builds tool schemas from type hints and docstrings, and validates arguments with the same model.
- Runs the tool calls of one turn in parallel, with per-tool and per-turn timeouts.
- Lets a tool opt into stricter rules: run alone, run in order, reuse results, cap calls, or ask for approval.
- Turns every tool failure into a message the model can read, so bad model output does not crash the loop.
- Retries rate limits, server errors and network failures with exponential backoff and jitter.
- Stops after a fixed number of turns and reports a status instead of raising.
- Records a conversation to JSON and replays it offline to show what changed.

## Status

- **Version:** 0.1.0, paused here for now.
- **Offline:** 280 unit tests pass with the network blocked.
- **Groq:** tested live. Two complete runs passed 19 and 17 of 20 prompts; [later runs were cut short](#live-results).
- **OpenAI and Anthropic:** no call to the real APIs has completed.
- **Never run live:** execution policies and trace recording.

## Contents

[Quickstart](#quickstart) · [Execution policies](#execution-policies) · [Traces and replay](#traces-and-replay) · [Other providers](#other-providers) · [Tests](#tests) · [How it works](#how-it-works) · [Sample tools](#sample-tools-use-fixed-data) · [License](#license)

## Quickstart

Needs Python 3.11 or newer.

```bash
git clone https://github.com/krrish612/Latch.git
cd Latch
python -m venv .venv
source .venv/bin/activate      # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
cp .env.example .env           # then put your GROQ_API_KEY in .env
```

`.env` is ignored by git. Never commit it.

Install Latch from this repo, as above. The `latch` package on PyPI belongs to LatchBio and is a different project.

The default model is `qwen/qwen3.8-27b`, which [supports parallel tool calls](https://console.groq.com/docs/tool-use). It is a [Groq preview model](https://console.groq.com/docs/models), so Groq may withdraw it at short notice. To use another model, set `GROQ_MODEL` in `.env`.

```python
from toolcall import Settings, run_conversation
from toolcall.client import make_client
from toolcall.tools import default_registry

registry = default_registry()

@registry.register(timeout_s=2)
def word_count(text: str) -> int:
    """Count the words in a text.

    Args:
        text: The text to count.
    """
    return len(text.split())

settings = Settings.from_env()
result = run_conversation(
    "What's the weather in Paris and Tokyo?",
    client=make_client(settings), registry=registry, settings=settings,
)
print(result.status, result.text)
```

`result.status` is `ok`, `max_turns`, `truncated` or `api_error`.

## Execution policies

Tools run in parallel by default. Options on `register()` change that for one tool:

| Option | Effect |
|---|---|
| `concurrency="exclusive"` | Runs alone: waits for earlier calls and holds back later ones |
| `sync_group="ledger"` | Runs one at a time, in call order, with other tools in the same group |
| `cache=True` | Reuses the result of an identical successful call in the same conversation |
| `max_calls=3` | Runs at most 3 times per conversation, then returns an error to the model |
| `requires_approval=True` | Runs only if `approval_handler(name, args)` returns `True` |

```python
@registry.register(concurrency="exclusive", requires_approval=True)
def delete_note(note_id: int) -> str:
    """Delete a note.

    Args:
        note_id: The note to delete.
    """
    return f"deleted {note_id}"

def ask(name: str, args: dict) -> bool:
    return input(f"Run {name} with {args}? [y/N] ").strip().lower() == "y"

result = run_conversation(
    "Delete note 7.",
    client=make_client(settings), registry=registry, settings=settings,
    approval_handler=ask,
)
```

Without an `approval_handler`, a tool that needs approval never runs. The details and limits are in [record 06](docs/decisions/06-execution-policies.md).

## Traces and replay

`record_conversation()` takes the same arguments as `run_conversation()` and also returns a trace. `replay()` feeds the recorded model responses through your current tools, without calling Groq, and lists what changed:

```python
from toolcall.trace import load_trace, record_conversation, replay, save_trace

result, trace = record_conversation(
    "What's the weather in Paris?",
    client=make_client(settings), registry=registry, settings=settings,
)
save_trace(trace, "trace.json")

report = replay(load_trace("trace.json"), registry)
print(report.ok, report.drift, report.skipped)
```

- **Replay runs your tools for real**, except those with `requires_approval`. Name any other tool that has side effects or uses the network in `skip_tools=[...]`.
- **A trace is as private as the conversation.** It contains the prompt, arguments and tool output in plain text. Only the Groq API key is removed.

The details are in [record 07](docs/decisions/07-trace-and-replay.md).

## Other providers

Groq is the default. To use OpenAI or Anthropic, install their SDK yourself and wrap its client:

```python
import anthropic
from toolcall.providers import AnthropicAdapter  # or OpenAIAdapter

result = run_conversation(
    "What's the weather in Paris?",
    client=AnthropicAdapter(anthropic.Anthropic(max_retries=0)), registry=registry,
    settings=Settings(model="claude-opus-5-6", max_completion_tokens=4096),
)
```

**These two adapters have never completed a call to the real APIs.** They are tested offline, with fakes and through the real SDKs with mocked responses.

- **GPT-5.4 to 5.6:** use `OpenAIAdapter(client, reasoning_effort="none")`. OpenAI's Chat Completions API [does not support tool calls](https://developers.openai.com/api/docs/guides/migrate-to-responses) on these models with any other value.
- **GPT-6 Astra and GPT-6.1 Sol are not supported yet.** They need OpenAI's Responses API for tool calls.
- **Parallel calls on OpenAI:** `parallel_tool_calls` is sent only if you set it, as in `OpenAIAdapter(client, parallel_tool_calls=False)`.
- **Timeout:** `Settings.request_timeout_s` (60 seconds) applies to every request and replaces a timeout set on the client. This includes Groq clients.
- **Temperature:** `Settings.temperature` is not sent, because many of their models reject it.

The other limits are in [record 08](docs/decisions/08-provider-adapters.md).

## Tests

```bash
python -m pytest
```

The unit tests block network access and need no API key.

GitHub Actions is set up to run them on pull requests and pushes to `main`, along with `ruff check .` and `pyright toolcall tests`. It makes no Groq calls.

The end-to-end runner sends 20 prompts to the real Groq API, which uses your quota. It only starts when `RUN_E2E=1`:

```bash
RUN_E2E=1 python -m tests.e2e.run_e2e
# Windows PowerShell: $env:RUN_E2E = "1"; python -m tests.e2e.run_e2e
```

### Live results

Two complete live runs on `qwen/qwen3.8-27b` passed 19 and 17 of 20 prompts. Two later runs with a lower output limit were cut short: one passed 11 before the daily quota ran out, and one passed 15 of the 16 prompts it finished.

- `error-negative-root` failed every time. The second run showed why: the model sent `16` instead of `-16`. The first and fourth runs did not record arguments.
- Two more prompts failed in the second run, because Groq rejected requests that reserved 1,024 output tokens. The default is now 512. Both prompts passed in the fourth run, and that error has not come back, but no complete run has used 512 yet.
- No prompt covers the execution policies or trace recording.
- A fifth run, for the adapters, got no model answer: there was no OpenAI key, and Anthropic refused the one request because the account was low on credit.

If your Groq tier allows more and answers come back as `truncated`, raise the limit with `Settings(max_completion_tokens=...)`. Details are in the [build log](docs/BUILD_LOG.md).

## How it works

`run_conversation()` sends the prompt and tool schemas to the model. If the model asks for tools, Latch runs them, sends the results back, and repeats until the model answers.

| File | Role |
|---|---|
| `toolcall/schema.py`, `registry.py` | Python function → tool schema and argument validator |
| `toolcall/executor.py` | Scheduling, execution policies, timeouts, argument checks |
| `toolcall/errors.py` | `ToolError`, `ProviderError` and model-facing error messages |
| `toolcall/client.py` | Groq client and retries |
| `toolcall/loop.py` | The conversation loop |
| `toolcall/trace.py` | Recording a conversation to JSON and replaying it offline |
| `toolcall/providers.py` | Adapters for OpenAI and Anthropic clients |
| `toolcall/config.py` | Defaults: model, timeouts, retries, turn limit |
| `toolcall/tools/` | Five sample tools |

The reasoning behind each part is in [docs/decisions](docs/decisions/README.md). What was built, skipped and tested in each step is in the [build log](docs/BUILD_LOG.md).

## Sample tools use fixed data

The weather, stock and currency tools work offline and return **made-up or fixed values**, not live data. Do not use them for real decisions. The calculator and square root tools compute real results.

## License

[MIT](LICENSE)

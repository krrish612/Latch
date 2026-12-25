# Latch

A small Python layer that lets models on the [Groq](https://groq.com) API call your Python functions as tools.

- Builds tool schemas from type hints and docstrings, and validates arguments with the same model.
- Runs the tool calls of one turn in parallel, with per-tool and per-turn timeouts.
- Turns every tool failure into a message the model can read, so bad model output does not crash the loop.
- Retries rate limits, server errors and network failures with exponential backoff and jitter.
- Stops after a fixed number of turns and reports a status instead of raising.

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

> **Set `GROQ_MODEL` too, unless you have a Groq enterprise contract.** The default, `llama-3.3-70b-versatile`, was [shut down for free and developer accounts](https://console.groq.com/docs/deprecations) on 2026-08-16. As of December 2026, Groq lists `qwen/qwen3.8-27b` as [supporting parallel tool use](https://console.groq.com/docs/tool-use):
>
> ```
> GROQ_MODEL=qwen/qwen3.8-27b
> ```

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

## Tests

```bash
python -m pytest
```

The unit tests block network access and need no API key.

The end-to-end runner sends 20 prompts to the real Groq API, which uses your quota. It only starts when `RUN_E2E=1`:

```bash
RUN_E2E=1 python -m tests.e2e.run_e2e
# Windows PowerShell: $env:RUN_E2E = "1"; python -m tests.e2e.run_e2e
```

## How it works

`run_conversation()` sends the prompt and tool schemas to Groq. If the model asks for tools, Latch runs them, sends the results back, and repeats until the model answers.

| File | Role |
|---|---|
| `toolcall/schema.py`, `registry.py` | Python function → tool schema and argument validator |
| `toolcall/executor.py` | Parallel execution, timeouts, argument checks |
| `toolcall/errors.py` | `ToolError` and model-facing error messages |
| `toolcall/client.py` | Groq client and retries |
| `toolcall/loop.py` | The conversation loop |
| `toolcall/config.py` | Defaults: model, timeouts, retries, turn limit |
| `toolcall/tools/` | Five sample tools |

The reasoning behind each part is in [docs/decisions](docs/decisions/README.md). What was built, skipped and tested in each step is in the [build log](docs/BUILD_LOG.md).

## Sample tools use fixed data

The weather, stock and currency tools work offline and return **made-up or fixed values**, not live data. Do not use them for real decisions. The calculator and square root tools compute real results.

## License

[MIT](LICENSE)

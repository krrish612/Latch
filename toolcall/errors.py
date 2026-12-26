"""Error types and model-facing error formatting. See docs/decisions/03-error-handling.md."""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

MAX_ERROR_CHARS = 500


class ToolError(Exception):
    """A domain error raised by a tool. Its message is shown to the model verbatim."""


class MissingAPIKeyError(RuntimeError):
    """GROQ_API_KEY is not set. This is a configuration error, raised before any request."""


class ProviderError(Exception):
    """An API failure reported by an adapter in `toolcall/providers.py`."""

    def __init__(self, message: str, *, retryable: bool = False, response: Any = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.response = response  # its headers may ask for a wait


def truncate(text: str, limit: int = MAX_ERROR_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def error_content(message: str) -> str:
    """Content string for a failed tool message.

    Groq/OpenAI tool messages have no `is_error` flag, so a failure is signalled by a JSON
    object with a single "error" key, which models reliably read as a failure.
    """
    return json.dumps({"error": truncate(message)})


def format_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors(include_url=False):
        loc = ".".join(str(p) for p in err["loc"]) or "<arguments>"
        parts.append(f"{loc}: {err['msg']}")
    return "Invalid arguments: " + "; ".join(parts)

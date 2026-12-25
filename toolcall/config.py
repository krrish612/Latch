"""Runtime defaults. See docs/decisions/04-retries-and-timeouts.md."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

DEFAULT_MODEL = "qwen/qwen3.8-27b"


@dataclass(frozen=True)
class Settings:
    # Qwen 3.8 27B supports parallel tool calls on Groq; openai/gpt-oss-* models do not.
    model: str = DEFAULT_MODEL
    max_turns: int = 8
    temperature: float = 0.0
    # Below the 1,000 output tokens per minute of Groq's on-demand tier (decision 04).
    max_completion_tokens: int = 512

    # Tool execution (docs/decisions/02, 04)
    tool_timeout_s: float = 5.0
    batch_deadline_s: float = 15.0
    max_workers: int = 8

    # API retries (docs/decisions/04)
    max_retries: int = 5
    backoff_base_s: float = 1.0
    backoff_cap_s: float = 30.0
    max_retry_after_s: float = 60.0
    request_timeout_s: float = 60.0

    @classmethod
    def from_env(cls) -> "Settings":
        """Build settings, letting GROQ_MODEL (environment or `.env`) override the default model."""
        load_dotenv()
        return cls(model=os.environ.get("GROQ_MODEL") or DEFAULT_MODEL)

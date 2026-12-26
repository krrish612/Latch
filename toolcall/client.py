"""Groq client construction and retry with exponential backoff.

See docs/decisions/04-retries-and-timeouts.md.
"""

from __future__ import annotations

import logging
import os
import random
import time
from collections.abc import Callable
from typing import Any

import groq
from dotenv import load_dotenv

from toolcall.config import Settings
from toolcall.errors import MissingAPIKeyError, ProviderError

log = logging.getLogger(__name__)


def make_client(settings: Settings | None = None, api_key: str | None = None) -> groq.Groq:
    """Build a Groq client. The key comes from the argument, the environment, or `.env`.

    SDK-level retries are disabled (max_retries=0): call_with_backoff owns all retries.
    """
    settings = settings or Settings()
    load_dotenv()
    key = api_key or os.environ.get("GROQ_API_KEY")
    if not key:
        raise MissingAPIKeyError("GROQ_API_KEY is not set (add it to .env or the environment).")
    return groq.Groq(api_key=key, max_retries=0, timeout=settings.request_timeout_s)


def _error_code(exc: groq.APIStatusError) -> str | None:
    body = exc.body
    if isinstance(body, dict):
        inner = body.get("error", body)
        if isinstance(inner, dict):
            code = inner.get("code")
            return str(code) if code is not None else None
    return None


def is_retryable(exc: BaseException) -> bool:
    """Retry rate limits, server errors and network failures. Never retry other client errors.

    Groq-specific: a 400 with code `tool_use_failed` means the model produced a malformed tool
    call. That is sampling variance, not a bug in our request, so it is retried.
    """
    if isinstance(exc, ProviderError):
        return exc.retryable
    if isinstance(exc, groq.APIConnectionError):  # includes APITimeoutError
        return True
    if isinstance(exc, groq.APIStatusError):
        status = exc.status_code
        if status in (408, 409, 429) or status >= 500:
            return True
        if status == 400 and _error_code(exc) == "tool_use_failed":
            return True
    return False


def retry_after_seconds(exc: BaseException) -> float | None:
    """The server's requested wait, from `retry-after-ms` or `retry-after` (in seconds)."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    try:
        if headers.get("retry-after-ms") is not None:
            return float(headers["retry-after-ms"]) / 1000.0
        if headers.get("retry-after") is not None:
            return float(headers["retry-after"])
    except (TypeError, ValueError):
        return None
    return None


def compute_delay(attempt: int, base: float, cap: float, rng: Callable[[], float]) -> float:
    """Exponential backoff with full jitter: uniform(0, min(cap, base * 2**attempt))."""
    return rng() * min(cap, base * (2**attempt))


def call_with_backoff(
    create: Callable[..., Any],
    *,
    settings: Settings | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
    **kwargs: Any,
) -> Any:
    """Call `create(**kwargs)`, retrying retryable errors with backoff. Re-raises the last error.

    If the server asks for a wait longer than `max_retry_after_s` (for example, a daily quota),
    we give up right away instead of blocking for a long time.
    """
    s = settings or Settings()
    attempt = 0
    while True:
        try:
            return create(**kwargs)
        except Exception as exc:
            if not is_retryable(exc) or attempt >= s.max_retries:
                raise
            delay = compute_delay(attempt, s.backoff_base_s, s.backoff_cap_s, rng)
            server_wait = retry_after_seconds(exc)
            if server_wait is not None:
                if server_wait > s.max_retry_after_s:
                    log.warning("Server asked to wait %.1fs (> %.1fs cap); giving up.",
                                server_wait, s.max_retry_after_s)
                    raise
                delay = max(delay, server_wait)
            attempt += 1
            log.warning("Retryable error (%s); retry %d/%d in %.2fs",
                        type(exc).__name__, attempt, s.max_retries, delay)
            sleep(delay)

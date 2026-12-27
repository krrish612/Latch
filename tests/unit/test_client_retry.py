"""Retry classification, backoff and client construction. See decision 04."""

import groq
import pytest

from tests.fakes import connection_error, status_error
from toolcall import Settings, client
from toolcall.client import call_with_backoff, compute_delay, is_retryable, make_client
from toolcall.errors import MissingAPIKeyError


def run(errors, *, rng=lambda: 1.0, **settings):
    """Raise each error in turn, then succeed. Returns (result or exception, sleeps, attempts)."""
    script, sleeps, attempts = list(errors), [], []

    def create(**kwargs):
        attempts.append(kwargs)
        if script:
            raise script.pop(0)
        return "done"

    try:
        result = call_with_backoff(
            create, settings=Settings(**settings), sleep=sleeps.append, rng=rng, model="m"
        )
    except (groq.GroqError, ValueError) as exc:
        result = exc
    return result, sleeps, len(attempts)


@pytest.mark.parametrize(
    "error, expected",
    [
        (status_error(429), True),
        (status_error(500), True),
        (status_error(503), True),
        (status_error(408), True),
        (connection_error(), True),
        (status_error(400, body={"error": {"code": "tool_use_failed"}}), True),
        (status_error(400, body={"error": {"code": "invalid_request"}}), False),
        (status_error(400, body="not a dict"), False),
        (status_error(401), False),
        (status_error(404), False),
        (ValueError("bug"), False),
    ],
)
def test_which_errors_are_retryable(error, expected):
    assert is_retryable(error) is expected


def test_backoff_doubles_up_to_the_cap():
    result, sleeps, attempts = run([status_error(500)] * 5, backoff_cap_s=6)
    assert result == "done"
    assert sleeps == [1, 2, 4, 6, 6]
    assert attempts == 6


def test_jitter_scales_the_whole_delay():
    assert compute_delay(3, 1, 30, lambda: 0.0) == 0
    assert compute_delay(3, 1, 30, lambda: 0.25) == 2


def test_retries_run_out_and_the_last_error_is_raised():
    errors = [status_error(429) for _ in range(3)]
    result, sleeps, attempts = run(errors, max_retries=2)
    assert result is errors[2]
    assert (len(sleeps), attempts) == (2, 3)


def test_non_retryable_error_is_raised_at_once():
    error = status_error(401)
    assert run([error]) == (error, [], 1)


@pytest.mark.parametrize(
    "headers, expected",
    [
        ({"retry-after": "7"}, 7),
        ({"retry-after-ms": "2500", "retry-after": "9"}, 2.5),
        ({"retry-after": "0.1"}, 1),  # never shorter than our own backoff
        ({"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, 1),  # date form: use our own backoff
        ({"retry-after": "nan"}, 1),
        ({"retry-after": "-5"}, 1),
    ],
)
def test_retry_after_header(headers, expected):
    result, sleeps, _ = run([status_error(429, headers=headers)])
    assert result == "done"
    assert sleeps == [expected]


def test_gives_up_when_the_server_asks_for_a_very_long_wait():
    error = status_error(429, headers={"retry-after": "3600"})
    assert run([error]) == (error, [], 1)


def test_make_client_needs_a_key(monkeypatch):
    monkeypatch.setattr(client, "load_dotenv", lambda: None)
    with pytest.raises(MissingAPIKeyError):
        make_client()


def test_make_client_disables_sdk_retries(monkeypatch):
    monkeypatch.setattr(client, "load_dotenv", lambda: None)
    made = make_client(Settings(request_timeout_s=12), api_key="placeholder")
    assert (made.max_retries, made.timeout) == (0, 12)

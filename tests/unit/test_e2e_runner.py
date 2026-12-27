"""The E2E runner's own logic, checked offline with the scripted client."""

from collections import Counter

import pytest

from tests.e2e import run_e2e
from tests.e2e.cases import CASES, Case
from tests.fakes import (
    FakeClient,
    status_error,
    text_response,
    tool_call,
    tool_calls_response,
)
from toolcall import Settings
from toolcall.tools import default_registry

PARIS = tool_call("1", "get_weather", {"city": "Paris"})
TOKYO = tool_call("2", "get_weather", {"city": "Tokyo"})
NEGATIVE = tool_call("3", "square_root", {"x": -4})


def run(case, *script):
    return run_e2e.run_case(case, FakeClient(*script), default_registry(), Settings(max_retries=0))


def make_case(**kwargs):
    return Case("t", "test", "prompt", **kwargs)


def test_twenty_unique_cases_cover_every_category_and_only_real_tools():
    assert len({c.id for c in CASES}) == len(CASES) == 20
    assert Counter(c.category for c in CASES) == {
        "single": 4, "parallel": 4, "error": 5, "chained": 4, "no-tool": 3,
    }
    assert {name for c in CASES for name in c.tools} == set(default_registry().names())


def test_matching_run_passes_and_records_turns_and_latency():
    result = run(
        make_case(tools={"get_weather": 2}, min_parallel=2),
        tool_calls_response(PARIS, TOKYO), text_response("done"),
    )
    assert (result.passed, result.failures, result.turns) == (True, [], 2)
    assert result.tool_calls == ["get_weather", "get_weather"]
    assert result.latency_s >= 0


@pytest.mark.parametrize(
    "expected, script, failure",
    [
        ({"tools": {"get_weather": 1}}, [text_response("sunny")], "tools"),
        ({}, [tool_calls_response(PARIS), text_response("x")], "tools"),
        ({"tools": {"get_weather": 1}}, [tool_calls_response(PARIS, TOKYO), text_response("x")], "tools"),
        (
            {"tools": {"get_weather": 2}, "min_parallel": 2},
            [tool_calls_response(PARIS), tool_calls_response(TOKYO), text_response("x")],
            "parallel",
        ),
        (
            {"tools": {"get_weather": 2}, "min_turns": 3},
            [tool_calls_response(PARIS, TOKYO), text_response("x")],
            "turns",
        ),
        ({"tools": {"get_weather": 1}, "max_turns": 1}, [tool_calls_response(PARIS)], "status"),
        (
            {"tools": {"get_weather": 1}, "expect_error": True},
            [tool_calls_response(PARIS), text_response("x")],
            "error",
        ),
        ({"tools": {"square_root": 1}}, [tool_calls_response(NEGATIVE), text_response("x")], "error"),
        ({}, [status_error(401)], "status"),
    ],
    ids=["no-call", "unwanted-call", "extra-call", "not-parallel", "not-chained",
         "max-turns", "no-error", "unexpected-error", "api-error"],
)
def test_mismatch_fails_with_its_reason(expected, script, failure):
    result = run(make_case(**expected), *script)
    assert not result.passed
    assert any(f.startswith(failure) for f in result.failures), result.failures


def test_error_case_allows_the_model_to_retry_the_same_tool():
    result = run(
        make_case(tools={"square_root": 1}, expect_error=True),
        tool_calls_response(NEGATIVE), tool_calls_response(NEGATIVE), text_response("cannot"),
    )
    assert result.passed, result.failures


def test_report_shows_each_case_and_the_total(capsys):
    good = run(make_case(), text_response("hi"))
    bad = run(make_case(tools={"calculator": 1}), text_response("4"))
    run_e2e.print_report([good, bad])
    out = capsys.readouterr().out
    assert "PASS" in out and "FAIL" in out and "1/2 passed" in out


def test_failed_case_prints_arguments_error_flag_and_output_of_each_call(capsys):
    positive = tool_call("4", "square_root", {"x": 16})
    result = run(
        make_case(tools={"calculator": 1}),
        tool_calls_response(positive, NEGATIVE), tool_calls_response(PARIS), text_response("x"),
    )
    run_e2e.print_report([result])
    out = capsys.readouterr().out
    assert 'turn 1: square_root({"x": 16}) is_error=False -> {"x": 16.0, "result": 4.0}' in out
    assert 'turn 1: square_root({"x": -4}) is_error=True -> {"error": "Cannot take' in out
    assert 'turn 2: get_weather({"city": "Paris"}) is_error=False -> ' in out


def test_passed_case_prints_no_call_details(capsys):
    result = run(make_case(tools={"get_weather": 1}), tool_calls_response(PARIS), text_response("x"))
    run_e2e.print_report([result])
    assert "is_error" not in capsys.readouterr().out


def test_long_arguments_and_output_are_cut_short():
    long_call = tool_call("5", "get_weather", {"city": "x" * 5000})
    [detail] = run(make_case(), tool_calls_response(long_call), text_response("x")).details
    assert "..." in detail and len(detail) < 500


def test_failed_case_prints_how_long_it_waited_for_retries(monkeypatch, capsys):
    slept = []
    monkeypatch.setattr(run_e2e.time, "sleep", slept.append)
    limited = status_error(429, headers={"retry-after": "7"})
    client = FakeClient(limited, tool_calls_response(PARIS), limited, text_response("x"))
    result = run_e2e.run_case(make_case(), client, default_registry(), Settings())
    assert slept == [7, 7]  # it still really waits
    run_e2e.print_report([result])
    assert "retries: 2, waited 14.0s" in capsys.readouterr().out


def test_main_makes_no_client_unless_run_e2e_is_1(monkeypatch, capsys):
    monkeypatch.setattr(run_e2e, "load_dotenv", lambda: None)
    monkeypatch.setattr(run_e2e, "make_client", lambda settings: pytest.fail("client created"))
    assert run_e2e.main() == 2
    assert "RUN_E2E=1" in capsys.readouterr().out

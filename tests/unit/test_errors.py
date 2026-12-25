"""Every tool-level failure becomes an error outcome. One group per check in decision 03."""

import json

import pytest

from tests.fakes import tool_call
from toolcall import ToolRegistry, execute_tool_calls
from toolcall.errors import MAX_ERROR_CHARS, error_content
from toolcall.tools import default_registry


def run_one(name, arguments, registry=None):
    [outcome] = execute_tool_calls([tool_call("c1", name, arguments)], registry or default_registry())
    assert outcome.tool_call_id == "c1"
    return outcome


def error_of(outcome):
    assert outcome.is_error
    payload = json.loads(outcome.content)
    assert list(payload) == ["error"]
    return payload["error"]


def test_unknown_tool_lists_available_tools():
    error = error_of(run_one("get_wether", {}))
    assert "Unknown tool 'get_wether'" in error
    assert "get_weather" in error


@pytest.mark.parametrize("raw", ['{"x": 4', "{x: 4}", "not json", '{"x": NaN}', '{"x": Infinity}'])
def test_malformed_json(raw):
    assert "not valid JSON" in error_of(run_one("square_root", raw))


def test_json_nested_too_deeply():
    assert "nested too deeply" in error_of(run_one("square_root", '{"x":' + "[" * 200_000))


@pytest.mark.parametrize("raw, kind", [("[1]", "list"), ("4", "int"), ('"x"', "str"), ("null", "NoneType")])
def test_json_that_is_not_an_object(raw, kind):
    assert f"must be a JSON object, got {kind}" in error_of(run_one("square_root", raw))


@pytest.mark.parametrize(
    "name, arguments, field",
    [
        ("square_root", {}, "x: Field required"),
        ("square_root", "", "x: Field required"),
        ("square_root", {"x": "four"}, "x: Input should be a valid number"),
        ("square_root", '{"x": 1e999}', "x: Input should be a finite number"),
        ("square_root", {"x": 4, "y": 1}, "y: Extra inputs are not permitted"),
        ("get_weather", {"city": "Paris", "unit": "kelvin"}, "unit: Input should be"),
        ("convert_currency", {"amount": -5, "from_currency": "USD", "to_currency": "EUR"}, "amount:"),
    ],
)
def test_invalid_arguments_name_the_field(name, arguments, field):
    error = error_of(run_one(name, arguments))
    assert error.startswith("Invalid arguments: ")
    assert field in error


def test_numeric_strings_are_coerced():
    outcome = run_one("square_root", {"x": "16"})
    assert not outcome.is_error
    assert json.loads(outcome.content)["result"] == 4


def test_tool_error_message_reaches_the_model_verbatim():
    assert error_of(run_one("square_root", {"x": -4})) == (
        "Cannot take the square root of a negative number (-4.0)."
    )


def _registry_with(fn):
    registry = ToolRegistry()
    registry.register(fn)
    return registry


def test_unexpected_exception_is_contained():
    def boom():
        """Fail."""
        raise KeyError("missing")

    assert error_of(run_one("boom", {}, _registry_with(boom))) == "boom failed: KeyError: 'missing'"


def test_unserialisable_return_value():
    def bad():
        """Return an object."""
        return object()

    assert "non-serialisable value (object)" in error_of(run_one("bad", {}, _registry_with(bad)))


def test_long_errors_are_truncated():
    message = json.loads(error_content("x" * 10_000))["error"]
    assert len(message) == MAX_ERROR_CHARS
    assert message.endswith("...")

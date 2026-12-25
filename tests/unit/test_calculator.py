"""Calculator: correct arithmetic, and no way out of the AST whitelist."""

import pytest

from toolcall import ToolError
from toolcall.tools import calculator


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("(17 * 23) + 4", 395),
        ("2 + 3 * 4", 14),
        ("-7 // 2", -4),
        ("7 % 4", 3),
        ("2 ** 10", 1024),
        ("2 ** -1", 0.5),
        ("10 / 4", 2.5),
        ("10 / 5", 2),
        (" 1 + 1 ", 2),
    ],
)
def test_evaluates_arithmetic(expression, expected):
    assert calculator(expression)["result"] == expected


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('echo hi')",
        "().__class__.__bases__",
        "(1).real",
        "open('x')",
        "x + 1",
        "[1, 2] * 3",
        "'a' * 9",
        "True + 1",
        "2j * 2",
        "1 if 1 else 2",
        "1 < 2",
        "lambda: 1",
        "(y := 5)",
        "f'{1}'",
        "1 << 99",
        "~1",
    ],
)
def test_rejects_everything_outside_the_whitelist(expression):
    with pytest.raises(ToolError, match="Unsupported"):
        calculator(expression)


@pytest.mark.parametrize("expression", ["1 +", "", "import os", "1; 2", "(" * 150, "1\x002"])
def test_rejects_unparseable_input(expression):
    with pytest.raises(ToolError, match="Could not parse"):
        calculator(expression)


def test_caret_error_suggests_double_star():
    with pytest.raises(ToolError, match=r"Use '\*\*'"):
        calculator("2 ^ 3")


@pytest.mark.parametrize("expression", ["1 / 0", "1 // 0", "1 % 0", "0 ** -1", "0.0 ** -2"])
def test_division_by_zero_is_a_tool_error(expression):
    with pytest.raises(ToolError, match="Division by zero"):
        calculator(expression)


@pytest.mark.parametrize("expression", ["9 ** 9 ** 9", "2 ** 999999999", "10.0 ** 400", "10**200 * 10**200"])
def test_huge_results_are_refused(expression):
    with pytest.raises(ToolError, match="too large"):
        calculator(expression)


@pytest.mark.parametrize("expression", ["1e999", "-1e999", "1e999 - 1e999", "1e308 * 10"])
def test_non_finite_results_are_refused(expression):
    with pytest.raises(ToolError, match="not a finite number"):
        calculator(expression)


def test_complex_results_are_refused():
    with pytest.raises(ToolError, match="complex"):
        calculator("(-8) ** 0.5")

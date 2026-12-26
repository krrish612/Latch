"""Safe arithmetic evaluator. Never uses eval/exec. See docs/decisions/03-error-handling.md."""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable
from typing import Annotated

from pydantic import Field

from toolcall.errors import ToolError

MAX_EXPRESSION_CHARS = 200
MAX_RESULT_BITS = 4096  # caps big-int growth (e.g. 9**9**9) before it is computed
MAX_ABS_INT = 10**300

_BIN_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _check_magnitude(value: float) -> float:
    if isinstance(value, float) and not math.isfinite(value):
        raise ToolError("Result is not a finite number.")
    if isinstance(value, int) and abs(value) > MAX_ABS_INT:
        raise ToolError("Result is too large.")
    return value


def _safe_pow(base: float, exp: float) -> float:
    if (
        isinstance(base, int) and isinstance(exp, int) and exp > 0 and abs(base) > 1
        and exp * abs(base).bit_length() > MAX_RESULT_BITS
    ):
        raise ToolError("Result is too large.")
    try:
        result = base**exp
    except OverflowError as exc:
        raise ToolError("Result is too large.") from exc
    except ZeroDivisionError as exc:  # 0 ** -1
        raise ToolError("Division by zero.") from exc
    if isinstance(result, complex):
        raise ToolError("Result is a complex number, which is not supported.")
    return result


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ToolError(f"Unsupported literal: {node.value!r}. Only numbers are allowed.")
        return _check_magnitude(node.value)  # a literal such as 1e999 is already inf
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _check_magnitude(_UNARY_OPS[type(node.op)](_eval_node(node.operand)))
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.BitXor):
            raise ToolError("'^' is not supported. Use '**' for exponentiation.")
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise ToolError(f"Unsupported operator: {type(node.op).__name__}.")
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow):
            return _check_magnitude(_safe_pow(left, right))
        try:
            return _check_magnitude(op(left, right))
        except ZeroDivisionError as exc:
            raise ToolError("Division by zero.") from exc
        except OverflowError as exc:
            raise ToolError("Result is too large.") from exc
    raise ToolError(
        f"Unsupported expression element: {type(node).__name__}. "
        "Only numbers, + - * / // % ** and parentheses are allowed."
    )


def calculator(
    expression: Annotated[str, Field(min_length=1, max_length=MAX_EXPRESSION_CHARS)],
) -> dict:
    """Evaluate an arithmetic expression and return the numeric result.

    Args:
        expression: Arithmetic using numbers, + - * / // % ** and parentheses,
            e.g. "(17 * 23) + 4". No variables or functions.
    """
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise ToolError(f"Could not parse expression: {exc.msg}.") from exc
    try:
        result = _eval_node(tree)
    except RecursionError as exc:
        raise ToolError("Expression is nested too deeply.") from exc
    if isinstance(result, float) and result.is_integer() and abs(result) < 2**53:
        result = int(result)
    return {"expression": expression, "result": result}

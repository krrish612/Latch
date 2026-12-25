"""The five built-in offline tools."""

from __future__ import annotations

from toolcall.registry import ToolRegistry
from toolcall.tools.calculator import calculator
from toolcall.tools.currency import convert_currency
from toolcall.tools.math_tools import square_root
from toolcall.tools.stocks import get_stock_price
from toolcall.tools.weather import get_weather

ALL_TOOLS = (get_weather, calculator, convert_currency, get_stock_price, square_root)


def default_registry() -> ToolRegistry:
    """A fresh registry containing all five built-in tools."""
    registry = ToolRegistry()
    for fn in ALL_TOOLS:
        registry.register(fn)
    return registry


__all__ = [
    "ALL_TOOLS",
    "calculator",
    "convert_currency",
    "default_registry",
    "get_stock_price",
    "get_weather",
    "square_root",
]

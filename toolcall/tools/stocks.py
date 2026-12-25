"""Offline, deterministic stock quotes (fixture data)."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from toolcall.errors import ToolError

STOCK_FIXTURES: dict[str, float] = {
    "AAPL": 189.84,
    "MSFT": 415.50,
    "GOOGL": 141.80,
    "AMZN": 178.25,
    "NVDA": 875.30,
    "TSLA": 175.40,
}
AS_OF = "2026-01-02 (fixture)"


def get_stock_price(
    ticker: Annotated[str, Field(min_length=1, max_length=10)],
) -> dict:
    """Get the latest share price in USD for a stock ticker symbol.

    Args:
        ticker: Stock ticker symbol, e.g. "AAPL".
    """
    symbol = ticker.strip().upper()
    if symbol not in STOCK_FIXTURES:
        raise ToolError(
            f"Unknown ticker '{ticker}'. Known tickers: {', '.join(STOCK_FIXTURES)}."
        )
    return {"ticker": symbol, "price": STOCK_FIXTURES[symbol], "currency": "USD", "as_of": AS_OF}

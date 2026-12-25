"""Offline currency conversion with Decimal arithmetic (fixed rate table)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated

from pydantic import Field

from toolcall.errors import ToolError

# Units of each currency per 1 USD. Strings so the Decimals are exact.
USD_RATES: dict[str, Decimal] = {
    "USD": Decimal("1"),
    "EUR": Decimal("0.92"),
    "GBP": Decimal("0.79"),
    "JPY": Decimal("151.50"),
    "INR": Decimal("83.20"),
    "AUD": Decimal("1.52"),
    "CAD": Decimal("1.36"),
}

_CENTS = Decimal("0.01")
_RATE_PLACES = Decimal("0.000001")

CurrencyCode = Annotated[str, Field(min_length=3, max_length=3, description="ISO 4217 code")]


def _rate(code: str) -> Decimal:
    rate = USD_RATES.get(code.upper())
    if rate is None:
        raise ToolError(
            f"Unsupported currency '{code}'. Supported: {', '.join(USD_RATES)}."
        )
    return rate


def convert_currency(
    amount: Annotated[float, Field(gt=0, allow_inf_nan=False)],
    from_currency: CurrencyCode,
    to_currency: CurrencyCode,
) -> dict:
    """Convert an amount of money from one currency to another using fixed reference rates.

    Args:
        amount: Amount of money to convert. Must be positive.
        from_currency: ISO 4217 code of the source currency, e.g. "USD".
        to_currency: ISO 4217 code of the target currency, e.g. "EUR".
    """
    src, dst = from_currency.upper(), to_currency.upper()
    src_rate, dst_rate = _rate(src), _rate(dst)
    # str() gives the shortest repr of the float, so 0.1 becomes Decimal("0.1") exactly.
    value = Decimal(str(amount))
    rate = dst_rate / src_rate
    try:
        # Multiply before dividing: a pre-rounded rate would push exact half-cents down.
        converted = (value * dst_rate / src_rate).quantize(_CENTS, rounding=ROUND_HALF_UP)
        rounded_amount = value.quantize(_CENTS, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ToolError("Amount is too large to convert.") from exc
    return {
        "amount": str(rounded_amount),
        "from_currency": src,
        "to_currency": dst,
        "rate": str(rate.quantize(_RATE_PLACES, rounding=ROUND_HALF_UP)),
        "converted": str(converted),
    }

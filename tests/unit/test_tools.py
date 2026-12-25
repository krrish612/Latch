"""Currency, weather, stocks and square root."""

import pytest

from toolcall import ToolError
from toolcall.tools import convert_currency, get_stock_price, get_weather, square_root


def test_converts_currency_case_insensitively():
    assert convert_currency(100, "usd", "Eur") == {
        "amount": "100.00",
        "from_currency": "USD",
        "to_currency": "EUR",
        "rate": "0.920000",
        "converted": "92.00",
    }


@pytest.mark.parametrize(
    "amount, src, dst, expected",
    [
        (0.125, "USD", "USD", "0.13"),  # half a cent rounds up, not to even
        (119.89, "AUD", "USD", "78.88"),  # 119.89 / 1.52 is exactly 78.875
        (133.95, "AUD", "USD", "88.13"),  # 133.95 / 1.52 is exactly 88.125
    ],
)
def test_currency_rounds_exact_half_cents_up(amount, src, dst, expected):
    assert convert_currency(amount, src, dst)["converted"] == expected


def test_unsupported_currency_lists_the_supported_ones():
    with pytest.raises(ToolError, match="Unsupported currency 'XYZ'. Supported: USD, EUR"):
        convert_currency(1, "USD", "XYZ")


def test_huge_amount_is_a_readable_tool_error():
    with pytest.raises(ToolError, match="too large"):
        convert_currency(1e300, "USD", "EUR")


def test_weather_ignores_case_and_surrounding_spaces():
    assert get_weather("  PARIS ") == {
        "city": "Paris", "temperature": 18.0, "unit": "celsius", "condition": "cloudy",
    }


def test_weather_in_fahrenheit():
    assert get_weather("Paris", "fahrenheit")["temperature"] == 64.4


def test_unknown_city():
    with pytest.raises(ToolError, match="No weather data for 'Atlantis'"):
        get_weather("Atlantis")


def test_stock_price():
    quote = get_stock_price(" aapl ")
    assert (quote["ticker"], quote["price"], quote["currency"]) == ("AAPL", 189.84, "USD")


def test_unknown_ticker():
    with pytest.raises(ToolError, match="Unknown ticker 'ZZZZ'"):
        get_stock_price("ZZZZ")


@pytest.mark.parametrize("x, expected", [(144, 12), (0, 0), (2.25, 1.5)])
def test_square_root(x, expected):
    assert square_root(x)["result"] == expected


def test_square_root_of_a_negative_number():
    with pytest.raises(ToolError, match="negative number"):
        square_root(-4)

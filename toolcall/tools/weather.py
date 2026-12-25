"""Offline, deterministic weather lookup (fixture data)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from toolcall.errors import ToolError

# city -> (temperature in Celsius, condition)
WEATHER_FIXTURES: dict[str, tuple[float, str]] = {
    "paris": (18.0, "cloudy"),
    "tokyo": (22.0, "sunny"),
    "london": (14.0, "light rain"),
    "new york": (20.0, "partly cloudy"),
    "sydney": (25.0, "sunny"),
    "mumbai": (31.0, "humid"),
}


def get_weather(
    city: Annotated[str, Field(min_length=1, max_length=100)],
    unit: Literal["celsius", "fahrenheit"] = "celsius",
) -> dict:
    """Get the current weather for a city.

    Args:
        city: City name, e.g. "Paris" or "New York".
        unit: Temperature unit for the result.
    """
    key = city.strip().lower()
    if key not in WEATHER_FIXTURES:
        known = ", ".join(c.title() for c in WEATHER_FIXTURES)
        raise ToolError(f"No weather data for '{city}'. Known cities: {known}.")
    celsius, condition = WEATHER_FIXTURES[key]
    temp = celsius if unit == "celsius" else round(celsius * 9 / 5 + 32, 1)
    return {"city": key.title(), "temperature": temp, "unit": unit, "condition": condition}

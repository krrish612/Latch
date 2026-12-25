"""The 20 E2E prompts and the tool-call pattern each one should produce."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    prompt: str
    tools: dict[str, int] = field(default_factory=dict)  # tool name -> expected number of calls
    min_parallel: int = 1  # most calls in one turn must reach this, when tools are expected
    min_turns: int = 1  # API round-trips; a chain of N dependent calls needs N + 1
    max_turns: int = 6
    expect_error: bool = False  # a tool must fail; the model may then retry the same tools


CASES: list[Case] = [
    # One tool, one call
    Case("single-weather", "single", "What's the weather in Paris right now?", {"get_weather": 1}),
    Case("single-stock", "single", "What is the current share price of AAPL?", {"get_stock_price": 1}),
    Case("single-currency", "single", "Convert 250 US dollars to euros.", {"convert_currency": 1}),
    Case("single-calculator", "single", "Use the calculator to work out (1847 * 293) + 5521.",
         {"calculator": 1}),
    # Independent calls that belong in the same turn
    Case("parallel-weather", "parallel", "What's the weather in Paris and in Tokyo?",
         {"get_weather": 2}, min_parallel=2),
    Case("parallel-stocks", "parallel", "Give me the share prices of AAPL, MSFT and NVDA.",
         {"get_stock_price": 3}, min_parallel=3),
    Case("parallel-mixed", "parallel", "I need two things: the weather in London, and the TSLA share price.",
         {"get_weather": 1, "get_stock_price": 1}, min_parallel=2),
    Case("parallel-three-tools", "parallel",
         "Tell me the weather in Sydney, convert 100 USD to JPY, and use the tool to get the square root of 1764.",
         {"get_weather": 1, "convert_currency": 1, "square_root": 1}, min_parallel=3),
    # A tool must return an error, and the run must still finish normally
    Case("error-negative-root", "error", "Call the square_root tool with x = -16 and tell me what it returns.",
         {"square_root": 1}, expect_error=True),
    Case("error-division-by-zero", "error",
         "Call the calculator tool with the expression 10 / 0 and tell me what it returns.",
         {"calculator": 1}, expect_error=True),
    Case("error-unknown-city", "error", "Use the weather tool to check the weather in Atlantis.",
         {"get_weather": 1}, expect_error=True),
    Case("error-unknown-ticker", "error", "Look up the share price for the ticker ZZZZ.",
         {"get_stock_price": 1}, expect_error=True),
    Case("error-unsupported-currency", "error", "Use the currency tool to convert 50 USD to XYZ.",
         {"convert_currency": 1}, expect_error=True),
    # Each call needs the previous result
    Case("chained-stock-currency", "chained",
         "Look up the AAPL share price in USD, then convert that exact price to EUR.",
         {"get_stock_price": 1, "convert_currency": 1}, min_turns=3),
    Case("chained-weather-root", "chained",
         "Look up the temperature in Sydney in celsius, then use the square_root tool on that temperature.",
         {"get_weather": 1, "square_root": 1}, min_turns=3),
    Case("chained-calculator-root", "chained",
         "First use the calculator for 48 * 27. Then use the square_root tool on the calculator's result.",
         {"calculator": 1, "square_root": 1}, min_turns=3),
    Case("chained-three-steps", "chained",
         "Look up the NVDA share price, then use the calculator to get the cost of 12 shares, "
         "then convert that total from USD to INR.",
         {"get_stock_price": 1, "calculator": 1, "convert_currency": 1}, min_turns=4),
    # No tool needed
    Case("none-greeting", "no-tool", "Hello! How are you today?"),
    Case("none-knowledge", "no-tool", "In one sentence, who wrote Romeo and Juliet?"),
    Case("none-writing", "no-tool", "Write a two-line poem about the sea."),
]

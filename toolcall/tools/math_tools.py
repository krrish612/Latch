"""Square root tool."""

from __future__ import annotations

import math
from typing import Annotated

from pydantic import Field

from toolcall.errors import ToolError


def square_root(x: Annotated[float, Field(allow_inf_nan=False)]) -> dict:
    """Compute the square root of a non-negative number.

    Args:
        x: The number to take the square root of. Must be >= 0.
    """
    if x < 0:
        raise ToolError(f"Cannot take the square root of a negative number ({x}).")
    return {"x": x, "result": math.sqrt(x)}

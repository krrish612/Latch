"""Name -> ToolSpec registry. See docs/decisions/01-schema-generation.md."""

from __future__ import annotations

from typing import Any, Callable, Iterator, overload

from toolcall.schema import ToolSpec, function_to_tool


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    @overload
    def register(self, fn: Callable[..., Any]) -> Callable[..., Any]: ...
    @overload
    def register(
        self, fn: None = None, *, name: str | None = None, timeout_s: float | None = None
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]: ...

    def register(self, fn=None, *, name=None, timeout_s=None):
        """Register a function as a tool. Works as `register(fn)` or `@register(timeout_s=2)`."""

        def _add(f: Callable[..., Any]) -> Callable[..., Any]:
            spec = function_to_tool(f, name=name, timeout_s=timeout_s)
            if spec.name in self._tools:
                raise ValueError(f"Tool '{spec.name}' is already registered.")
            self._tools[spec.name] = spec
            return f

        return _add(fn) if fn is not None else _add

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        """Tool definitions for the `tools=` request parameter."""
        return [spec.to_groq() for spec in self._tools.values()]

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def __iter__(self) -> Iterator[ToolSpec]:
        return iter(self._tools.values())

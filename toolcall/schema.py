"""Python function -> Groq/OpenAI tool definition + Pydantic validator.

See docs/decisions/01-schema-generation.md.
"""

from __future__ import annotations

import inspect
import re
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

Concurrency = Literal["parallel", "exclusive"]

_ARGS_HEADERS = {"args", "arguments", "parameters", "params"}
_OTHER_HEADERS = {"returns", "return", "raises", "yields", "examples", "example", "notes", "note"}
_ARG_LINE = re.compile(r"^(\*{0,2}\w+)\s*(?:\([^)]*\))?\s*:\s*(.*)$")


@dataclass(frozen=True)
class ToolSpec:
    """Everything the layer knows about one tool."""

    name: str
    description: str
    fn: Callable[..., Any]
    args_model: type[BaseModel]
    parameters: dict[str, Any]
    timeout_s: float | None = None
    # Execution policies (docs/decisions/06). Never sent to the model.
    concurrency: Concurrency = "parallel"
    sync_group: str | None = None
    cache: bool = False
    max_calls: int | None = None
    requires_approval: bool = False

    def to_groq(self) -> dict[str, Any]:
        """Tool definition in the Groq/OpenAI `tools=[...]` format."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def _parse_docstring(doc: str | None) -> tuple[str, dict[str, str]]:
    """Parse a Google-style docstring into (description, {param: description})."""
    lines = inspect.cleandoc(doc or "").splitlines()
    summary: list[str] = []
    params: dict[str, str] = {}
    section: str | None = None
    current: str | None = None
    arg_indent: int | None = None

    for raw in lines:
        stripped = raw.strip()
        header = stripped[:-1].strip().lower() if stripped.endswith(":") else None
        if header in _ARGS_HEADERS:
            section, current, arg_indent = "args", None, None
            continue
        if header in _OTHER_HEADERS:
            section, current = "other", None
            continue

        if section is None:
            summary.append(stripped)
        elif section == "args" and stripped:
            indent = len(raw) - len(raw.lstrip())
            match = _ARG_LINE.match(stripped)
            if match and (arg_indent is None or indent <= arg_indent):
                arg_indent = indent
                pname = str(match.group(1)).lstrip("*")
                params[pname] = str(match.group(2)).strip()
                current = pname
            elif current is not None:
                params[current] = f"{params[current]} {stripped}".strip()

    description = re.sub(r"\s+", " ", " ".join(summary)).strip()
    return description, params


_SCHEMA_LIST_KEYS = ("anyOf", "allOf", "oneOf", "prefixItems")


def _clean_schema(schema: Any) -> Any:
    """Recursively drop Pydantic's auto-generated `title` keywords.

    Only removes `title` where it is a schema keyword. A *property* named "title" is a key of
    `properties` and is kept.
    """
    if not isinstance(schema, dict):
        return schema
    out = {k: v for k, v in schema.items() if not (k == "title" and isinstance(v, str))}
    if isinstance(out.get("properties"), dict):
        out["properties"] = {k: _clean_schema(v) for k, v in out["properties"].items()}
    if isinstance(out.get("$defs"), dict):
        out["$defs"] = {k: _clean_schema(v) for k, v in out["$defs"].items()}
    for key in ("items", "additionalProperties", "not"):
        if isinstance(out.get(key), dict):
            out[key] = _clean_schema(out[key])
    for key in _SCHEMA_LIST_KEYS:
        if isinstance(out.get(key), list):
            out[key] = [_clean_schema(s) for s in out[key]]
    return out


def function_to_tool(
    fn: Callable[..., Any],
    *,
    name: str | None = None,
    timeout_s: float | None = None,
    concurrency: Concurrency = "parallel",
    sync_group: str | None = None,
    cache: bool = False,
    max_calls: int | None = None,
    requires_approval: bool = False,
) -> ToolSpec:
    """Build a ToolSpec from a typed, documented function.

    Raises TypeError at registration time (not at call time) when the function cannot be
    described: missing annotations, *args/**kwargs, or no description. Raises ValueError for an
    invalid policy, so that a typo cannot silently fall back to parallel execution.
    """
    tool_name = name or fn.__name__
    if concurrency not in typing.get_args(Concurrency):
        raise ValueError(f"Tool '{tool_name}': concurrency must be 'parallel' or 'exclusive'.")
    if max_calls is not None and max_calls < 1:
        raise ValueError(f"Tool '{tool_name}': max_calls must be at least 1.")
    description, param_docs = _parse_docstring(fn.__doc__)
    if not description:
        raise TypeError(f"Tool '{tool_name}' needs a docstring summary to use as its description.")

    hints = typing.get_type_hints(fn, include_extras=True)
    fields: dict[str, Any] = {}
    for pname, param in inspect.signature(fn).parameters.items():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            raise TypeError(f"Tool '{tool_name}': *args/**kwargs cannot be described as a schema.")
        if pname not in hints:
            raise TypeError(f"Tool '{tool_name}': parameter '{pname}' has no type annotation.")
        default = ... if param.default is inspect.Parameter.empty else param.default
        fields[pname] = (hints[pname], Field(default, description=param_docs.get(pname)))

    model = create_model(
        f"{tool_name}_args",
        # "constants" keeps Infinity and null apart in the cache key (decision 06).
        __config__=ConfigDict(extra="forbid", ser_json_inf_nan="constants"),
        **fields,
    )
    parameters = _clean_schema(model.model_json_schema())
    parameters.setdefault("properties", {})
    parameters.setdefault("required", [])

    return ToolSpec(
        name=tool_name,
        description=description,
        fn=fn,
        args_model=model,
        parameters=parameters,
        timeout_s=timeout_s,
        concurrency=concurrency,
        sync_group=sync_group,
        cache=cache,
        max_calls=max_calls,
        requires_approval=requires_approval,
    )

"""Function -> Groq tool schema. See docs/decisions/01-schema-generation.md."""

from typing import Literal

import pytest

from toolcall import ToolRegistry, function_to_tool
from toolcall.tools import default_registry


def search(query: str, limit: int = 10, order: Literal["asc", "desc"] = "asc") -> dict:
    """Search the
    catalogue.

    Args:
        query: Words to look for,
            separated by spaces.
        limit (int): Maximum number of results.
        order: Sort order.

    Returns:
        A dict of results.
    """
    return {"query": query, "limit": limit, "order": order}


def test_schema_has_the_groq_function_shape():
    assert function_to_tool(search).to_groq() == {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Search the catalogue.",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "query": {"type": "string", "description": "Words to look for, separated by spaces."},
                    "limit": {"type": "integer", "default": 10, "description": "Maximum number of results."},
                    "order": {
                        "type": "string",
                        "enum": ["asc", "desc"],
                        "default": "asc",
                        "description": "Sort order.",
                    },
                },
                "required": ["query"],
            },
        },
    }


def test_function_without_parameters_still_has_properties_and_required():
    def ping():
        """Check the service."""

    params = function_to_tool(ping).parameters
    assert params["properties"] == {}
    assert params["required"] == []


def test_property_named_title_is_kept():
    def add_book(title: str):
        """Add a book.

        Args:
            title: Book title.
        """

    props = function_to_tool(add_book).parameters["properties"]
    assert props == {"title": {"type": "string", "description": "Book title."}}


def _untyped(x):
    """Doc."""


def _no_doc(x: int):
    return x


def _var_args(*items: int):
    """Doc."""


@pytest.mark.parametrize(
    "fn, message",
    [(_untyped, "no type annotation"), (_no_doc, "docstring"), (_var_args, "cannot be described")],
)
def test_undescribable_functions_fail_at_registration(fn, message):
    with pytest.raises(TypeError, match=message):
        function_to_tool(fn)


def test_every_builtin_tool_parameter_is_described():
    for schema in default_registry().schemas():
        function = schema["function"]
        assert function["description"]
        for name, prop in function["parameters"]["properties"].items():
            assert prop.get("description"), f"{function['name']}.{name} has no description"


def test_registry_rejects_duplicate_names():
    registry = ToolRegistry()
    registry.register(search)
    with pytest.raises(ValueError, match="already registered"):
        registry.register(search)


def test_register_decorator_applies_name_and_timeout():
    registry = ToolRegistry()

    @registry.register(name="lookup", timeout_s=2)
    def fn(x: int):
        """Look up x."""

    assert registry.names() == ["lookup"]
    spec = registry.get("lookup")
    assert spec is not None and spec.timeout_s == 2

# 01 — Schema generation

**Status:** Proposed

## 1. What it is

Each tool is a plain Python function with type hints and a docstring. At registration time, `function_to_tool(fn)`:

1. Reads the signature with `inspect.signature` and the resolved types with `typing.get_type_hints`.
2. Parses the docstring: the first paragraph becomes the tool `description`, and the `Args:` section supplies a description for each parameter.
3. Calls `pydantic.create_model(f"{fn.__name__}_Args", **fields)`. Each field is `(annotation, Field(default, description=...))`. A parameter with no default is required.
4. Calls `model.model_json_schema()`, strips the Pydantic-only noise (the top-level `title` and per-property `title`), and returns:

```python
{"name": fn.__name__, "description": "...", "input_schema": {"type": "object", "properties": {...}, "required": [...]}}
```

The generated Pydantic model is kept in the registry next to the function. At call time the **same model** validates and coerces the model's `input` before the function runs (see [03](03-error-handling.md)).

## 2. Why we chose this approach

- **One source of truth.** The function signature defines the schema sent to Claude *and* the validator applied to Claude's arguments, so the two can't drift apart.
- **Claude API requirement.** `tools[].input_schema` must be a JSON Schema object. Pydantic v2 produces standard JSON Schema, including `enum` for `Literal`, numeric bounds from `Field(ge=..., le=...)`, and `$defs` for nested models.
- **Better tool selection.** Claude picks tools and fills arguments mostly from `description` fields. Pulling them from docstrings means every parameter gets a description without duplicated text.
- **DX.** Adding a tool means writing a normal, testable function. No JSON to hand-maintain.

## 3. Tradeoffs / Alternatives skipped

| Alternative | Why we skipped it |
|---|---|
| Hand-written JSON schemas per tool | Duplicates the signature, drifts silently, and nothing enforces it at call time. |
| Declare a Pydantic `BaseModel` class per tool by hand | Works, but costs a boilerplate class per function. `create_model` derives the same thing automatically. Hand-written models remain an escape hatch for complex nested inputs. |
| A third-party decorator library | Adds a dependency for about 60 lines of code we fully control and can test. |
| `jsonschema` validation at call time | Validates without coercing (for example `"3"` → `3.0`), and it would be a second schema path. Pydantic gives both from one model. |

**Known costs:**
- Docstring parsing is convention-bound (Google-style `Args:`). A parameter with no docstring entry gets no description, so unit tests assert that every parameter of every registered tool has one.
- Pydantic's schema output can include constructs (`anyOf` with `null` for `Optional`, `$defs`) that are valid but verbose. We accept that rather than post-process deeply.
- Validation is lax by default (Pydantic coerces `"3"` to `3`). That's intentional, because models occasionally stringify numbers. Strict mode is a per-field opt-in.

## 4. Where it lives (planned)

| Item | Location |
|---|---|
| Schema builder | `toolcall/schema.py` → `function_to_tool(fn) -> ToolSpec` |
| Docstring parser | `toolcall/schema.py` → `_parse_docstring(doc) -> tuple[str, dict[str, str]]` |
| Title stripping | `toolcall/schema.py` → `_clean_schema(schema) -> dict` |
| Registry (function + model + schema) | `toolcall/registry.py` → `ToolRegistry.register(fn)`, `.schemas()`, `.get(name)` |
| Tool definitions | `toolcall/tools/` → `weather.py`, `calculator.py`, `currency.py`, `stocks.py`, `math_tools.py` |
| Tests | `tests/unit/test_schema.py` |

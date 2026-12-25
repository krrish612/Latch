# 01 — Schema generation

**Status:** Accepted (Groq). The original Anthropic-specific design is **Superseded**; see section 5.

## 1. What it is

Each tool is a plain Python function with type hints and a docstring. At registration time, `function_to_tool(fn)`:

1. Reads the signature with `inspect.signature` and the resolved types with `typing.get_type_hints`.
2. Parses the docstring: the text before the first section header becomes the tool `description`, and the `Args:` section supplies a description for each parameter.
3. Calls `pydantic.create_model(f"{tool_name}_args", **fields)` with `extra="forbid"`. Each field is `(annotation, Field(default, description=...))`. A parameter with no default is required.
4. Calls `model.model_json_schema()`, strips Pydantic's auto-generated `title` keywords, and stores the result in a `ToolSpec`. `ToolSpec.to_groq()` returns the Groq/OpenAI shape:

```python
{"type": "function", "function": {"name": "...", "description": "...",
    "parameters": {"type": "object", "properties": {...}, "required": [...], "additionalProperties": False}}}
```

The generated Pydantic model is kept in the registry next to the function. At call time the **same model** validates and coerces the parsed `function.arguments` before the function runs (see [03](03-error-handling.md)).

## 2. Why we chose this approach

- **One source of truth.** The function signature defines the schema sent to Groq *and* the validator applied to the model's arguments, so the two can't drift apart.
- **Groq API requirement.** `tools[].function.parameters` must be a JSON Schema object. Pydantic v2 produces standard JSON Schema, including `enum` for `Literal`, numeric bounds from `Field(ge=..., le=...)`, and `$defs` for nested models.
- **Better tool selection.** The model picks tools and fills arguments mostly from `description` fields. Pulling them from docstrings means every parameter gets a description without duplicated text.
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

## 4. Where it lives

| Item | Location |
|---|---|
| Schema builder | `toolcall/schema.py` → `function_to_tool(fn, *, name, timeout_s, ...) -> ToolSpec`; the policy options are in [06](06-execution-policies.md) |
| Groq tool format | `toolcall/schema.py` → `ToolSpec.to_groq()` |
| Docstring parser | `toolcall/schema.py` → `_parse_docstring(doc)` |
| Title stripping | `toolcall/schema.py` → `_clean_schema(schema)` |
| Registry | `toolcall/registry.py` → `ToolRegistry.register()`, `.schemas()`, `.get(name)` |
| Tool definitions | `toolcall/tools/` → `weather.py`, `calculator.py`, `currency.py`, `stocks.py`, `math_tools.py`; `default_registry()` in `__init__.py` |
| Tests | `tests/unit/test_schema.py`, `tests/unit/test_tools.py` |

## 5. Superseded design

This record was first written for the Anthropic Messages API, before any code existed. The project moved to Groq before implementation, so the left column was never built.

| Original (**Superseded**) | Current (**Accepted**) |
|---|---|
| `{"name", "description", "input_schema"}` | `{"type": "function", "function": {"name", "description", "parameters"}}` |
| Schema validates `input`, which arrives as an object | Schema validates `function.arguments` after parsing it from a JSON string |

## 6. Step-by-Step Implementation Log

1. Wrote `tests/unit/test_schema.py` with 9 tests: the exact Groq `function` shape, required and optional fields, functions without parameters, registration errors, and registry behaviour.
2. All 9 passed on the first run, so no bug was found and `schema.py` and `registry.py` are unchanged.
3. Because nothing failed, checked the tests against a deliberately broken copy (every parameter required, `title` not stripped). 2 tests failed, as they should.
4. **Choice:** compare the whole schema with one literal. A partial check would miss an extra or renamed key.
5. **Shortcut rejected:** snapshot files. The expected schema is short enough to read in the test.

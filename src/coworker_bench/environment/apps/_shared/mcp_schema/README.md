# mcp-schema

Flat JSON schemas for the apps' MCP tools. Every app installs this one package by path
(`mcp-schema = { path = "../_shared/mcp_schema" }`), so every app shows the agent its tool
inputs the same way.

## Why flatten

Some providers' function calling (Gemini's, for one) accepts only a subset of JSON Schema:
no `$defs`/`$ref`, no `anyOf`, no `default`, no `title`. Pydantic writes all of them.

## What `flatten_schema` does

- Inlines every `#/$defs/<Model>` reference. The field's own keys (its description) stay.
- Turns `X | None` into `X`. A union of several types keeps its `anyOf` (minus the null
  branch), so the agent still sees every type it may send.
- Sets `"nullable": true` on a field that accepts null, and only on such a field.
- Drops `default`, `title`, and `discriminator` (its mapping points into the inlined `$defs`).
- Prefixes `(Optional)` to the description of every property that is not required, at any depth.

Everything else stays as pydantic wrote it: `oneOf`, `const`, `enum`, `minimum`, `pattern`,
`additionalProperties`, and so on.

## Use

```python
from mcp_schema import FlatBaseModel, OutputBaseModel, flatten_schema
from mcp_schema.middleware import FlattenInputSchemas  # needs fastmcp

mcp.add_middleware(FlattenInputSchemas())  # every listed tool gets a flat inputSchema
```

- `FlattenInputSchemas` flattens each tool's input schema when the server lists its tools.
  Output schemas are left alone.
- `OutputBaseModel` is plain `BaseModel`, for tool outputs. The MCP client validates structured
  output against the output schema, and needs pydantic's own `anyOf: [X, null]` to accept a
  `None` field.
- `FlatBaseModel` is a `BaseModel` whose `model_json_schema()` is flat. It does not change the
  schema a tool shows (the middleware does that); it matters only where code calls
  `model_json_schema()` itself.

"""Flatten a pydantic JSON schema into the plain subset every model provider accepts.

Inlines `$defs` references, drops `anyOf` null branches, `default`, `title` and `discriminator`, marks null-accepting fields `"nullable": true`, and prefixes each non-required property description with "(Optional)". Everything else, including `oneOf`, `enum` and `const`, is kept as pydantic wrote it.
"""

from copy import deepcopy
from typing import Any, Literal

from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema

_DROPPED_KEYS = frozenset({"$defs", "default", "discriminator"})
_DEFS_PREFIX = "#/$defs/"

Schema = dict[str, Any]
Defs = dict[str, Any]


def flatten_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a flat copy of `schema` (see the module docstring for what changes)."""
    flat = _flatten(schema, {}, frozenset())
    _mark_optional(flat)
    return flat


def _flatten(node: Any, defs: Defs, seen: frozenset[str]) -> Any:
    if isinstance(node, list):
        return [_flatten(item, defs, seen) for item in node]
    if not isinstance(node, dict):
        return node
    if isinstance(node.get("$defs"), dict):
        defs = {**defs, **node["$defs"]}

    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith(_DEFS_PREFIX) and ref[len(_DEFS_PREFIX) :] in defs:
        return _inline_ref(node, ref[len(_DEFS_PREFIX) :], defs, seen)
    if isinstance(node.get("anyOf"), list) and node["anyOf"]:
        return _collapse_any_of(node, defs, seen)
    return _keys(node, defs, seen)


def _keys(node: Schema, defs: Defs, seen: frozenset[str], skip: tuple[str, ...] = ()) -> Schema:
    """Flatten each value of `node`, dropping unsupported keywords and the keys in `skip`."""
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROPPED_KEYS or key in skip:
            continue
        if key == "title" and isinstance(value, str):  # metadata, not a property named "title"
            continue
        if key == "properties" and isinstance(value, dict):
            # Property names are data, not keywords: a field called "default" must survive.
            out[key] = {name: _flatten(prop, defs, seen) for name, prop in value.items()}
        else:
            out[key] = _flatten(value, defs, seen)
    return out


def _inline_ref(node: Schema, name: str, defs: Defs, seen: frozenset[str]) -> Schema:
    """Replace a `$ref` by the referenced schema; the field's own keys (its description) win."""
    siblings = _keys(node, defs, seen, skip=("$ref",))
    if name in seen:  # a model that contains itself: stop instead of inlining forever
        return {"type": "object", "description": f"(recursive reference: {name})", **siblings}
    return {**_flatten(deepcopy(defs[name]), defs, seen | {name}), **siblings}


def _collapse_any_of(node: Schema, defs: Defs, seen: frozenset[str]) -> Schema:
    out = _keys(node, defs, seen, skip=("anyOf",))
    branches = [b for b in node["anyOf"] if isinstance(b, dict)]
    real = [b for b in branches if b.get("type") != "null"]
    if len(real) == 1:
        out.update(_flatten(real[0], defs, seen))
    elif real:  # several real types: keep them all, so e.g. a cell still says number is fine
        out["anyOf"] = [_flatten(b, defs, seen) for b in real]
    if "description" in node:  # the field's own description beats the branch's
        out["description"] = node["description"]
    if len(real) < len(branches):
        out["nullable"] = True
    return out


_SUBSCHEMA_KEYS = ("items", "additionalProperties", "anyOf", "oneOf", "allOf", "prefixItems")


def _mark_optional(node: Any) -> None:
    """Prefix "(Optional)" to the description of every property that is not required."""
    if isinstance(node, list):
        for item in node:
            _mark_optional(item)
        return
    if not isinstance(node, dict):
        return
    properties = node.get("properties")
    if isinstance(properties, dict):
        required = set(node.get("required", ()))
        for name, prop in properties.items():
            if not isinstance(prop, dict):
                continue
            if name not in required:
                text = prop.get("description", "")
                if not text.startswith("(Optional)"):
                    prop["description"] = f"(Optional) {text}" if text else "(Optional)"
            _mark_optional(prop)
    for key in _SUBSCHEMA_KEYS:
        _mark_optional(node.get(key))


class FlatSchemaGenerator(GenerateJsonSchema):
    """Pydantic schema generator whose output has gone through `flatten_schema`."""

    def generate(self, schema, mode="validation"):
        return flatten_schema(super().generate(schema, mode))


class FlatBaseModel(BaseModel):
    """A BaseModel whose `model_json_schema()` is flat by default.

    This only changes `model_json_schema()` called on the model directly (calendar's
    `calendar_schema` tool returns it). The schema a tool shows the agent is flattened
    once, at listing time, by `mcp_schema.middleware.FlattenInputSchemas`, whatever base
    class its models use. Validation and serialisation are plain pydantic.
    """

    @classmethod
    def model_json_schema(
        cls,
        by_alias: bool = True,
        ref_template: str = "#/$defs/{model}",
        schema_generator: type[GenerateJsonSchema] = FlatSchemaGenerator,
        mode: Literal["validation", "serialization"] = "serialization",
        *,
        union_format: Literal["any_of", "primitive_type_array"] = "any_of",
    ) -> dict[str, Any]:
        return super().model_json_schema(
            by_alias=by_alias,
            ref_template=ref_template,
            schema_generator=schema_generator,
            mode=mode,
            union_format=union_format,
        )


# For a tool's *output* models. The MCP client checks structured output against the tool's
# outputSchema with jsonschema, which needs pydantic's own `anyOf: [X, null]`: a flattened
# output schema rejects every result that has a None field. So outputs stay plain BaseModel.
OutputBaseModel = BaseModel

# Outputs stay plain BaseModel: the MCP client validates structured output against pydantic's own `anyOf: [X, null]`,
# which a flattened schema would reject for any None field.

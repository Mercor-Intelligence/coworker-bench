"""Build `tool_catalog.json`, the shipped tool catalog, from a full repository checkout.

Inputs only a checkout has:

- `tests/tool_surface/golden/<app>.json`: what each app server lists (tool names in order, published input
  schemas). It decides which tools exist.
- `src/coworker_bench/environment/apps/<app>/`: the Python signatures behind the tools, read with `ast` so no
  app is imported. They decide what each argument accepts: the servers flatten their published schema (a union
  becomes `string`, `X | None` becomes `nullable`, `extra="forbid"` disappears) but still validate calls against
  the full Python types.

    PYTHONPATH=src uv run python -m coworker_bench.task.tool_catalog_build --write   # regenerate
    PYTHONPATH=src uv run python -m coworker_bench.task.tool_catalog_build --check   # exit 1 if stale
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Any, NamedTuple

from coworker_bench.task.tool_catalog import (
    APP_SERVERS,
    CATALOG_PATH,
    INJECTED_ARGUMENTS,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
APPS_DIR = REPO_ROOT / "src" / "coworker_bench" / "environment" / "apps"
GOLDEN_DIR = REPO_ROOT / "tests" / "tool_surface" / "golden"

# The request wrapper plus one level inside it; a third level prints a paragraph.
_EXPAND_DEPTH = 2
_SCALARS = {"str", "int", "float", "bool"}

_Field = tuple[str, "ast.expr | None", bool]


class _Model(NamedTuple):
    fields: list[_Field]
    closed: bool


def _text(node: ast.expr) -> str:
    return " ".join(ast.unparse(node).split())


def _descriptor(node: ast.expr | None, models: dict[str, _Model], depth: int) -> Any:
    """The checkable type of one annotation, or `("opaque", text)` when it cannot be modelled."""
    if node is None:
        return "any"
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "Annotated":
        # `Annotated[str, Field(...)]` carries a paragraph of prose; the type is the first element.
        inner = node.slice
        if isinstance(inner, ast.Tuple) and inner.elts:
            return _descriptor(inner.elts[0], models, depth)
    if isinstance(node, ast.Constant) and node.value is None:
        return "none"
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return ("union", (_descriptor(node.left, models, depth), _descriptor(node.right, models, depth)))
    if isinstance(node, ast.Name):
        if node.id in _SCALARS:
            return node.id
        model = models.get(node.id)
        # A parameter's own model expands even with no fields, since `{"request": {}}` is a valid call; deeper, a
        # fieldless class is some other class sharing the name.
        if model is not None and (depth == 0 or (depth < _EXPAND_DEPTH and model.fields)):
            return (
                "object",
                (
                    tuple(
                        (name, required, _descriptor(annotation, models, depth + 1))
                        for name, annotation, required in model.fields
                    ),
                    model.closed,
                ),
            )
        return ("opaque", node.id)
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        head, inner = node.value.id, node.slice
        if head in {"list", "List"}:
            return ("list", _descriptor(inner, models, depth))
        if head == "Optional":
            return ("union", (_descriptor(inner, models, depth), "none"))
        if head == "Literal":
            elements = inner.elts if isinstance(inner, ast.Tuple) else [inner]
            constants = [element for element in elements if isinstance(element, ast.Constant)]
            if len(constants) == len(elements):
                return ("literal", tuple(element.value for element in constants))
    return ("opaque", _text(node))


def _is_required(value: ast.expr | None) -> bool:
    if value is None:
        return True
    if isinstance(value, ast.Call) and getattr(value.func, "id", "") == "Field":
        return bool(value.args) and isinstance(value.args[0], ast.Constant) and value.args[0].value is ...
    return False


def _forbids_extra(node: ast.ClassDef) -> bool | None:
    """Whether the class sets `extra`, or None when it inherits the setting."""
    for item in node.body:
        if not (
            isinstance(item, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "model_config" for target in item.targets)
        ):
            continue
        if isinstance(item.value, ast.Call) and getattr(item.value.func, "id", "") == "ConfigDict":
            for keyword in item.value.keywords:
                if keyword.arg == "extra" and isinstance(keyword.value, ast.Constant):
                    return keyword.value.value == "forbid"
    return None


def _model_fields(app_dir: Path) -> dict[str, _Model]:
    """Every pydantic-style class in the app → its fields and whether it forbids extras."""
    bases: dict[str, list[str]] = {}
    own: dict[str, list[_Field]] = {}
    own_closed: dict[str, bool | None] = {}
    for py in sorted(app_dir.rglob("*.py")):
        try:
            tree = ast.parse(py.read_text())
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            bases[node.name] = [b.id for b in node.bases if isinstance(b, ast.Name)]
            own_closed[node.name] = _forbids_extra(node)
            own[node.name] = [
                (item.target.id, item.annotation, _is_required(item.value))
                for item in node.body
                if isinstance(item, ast.AnnAssign)
                and isinstance(item.target, ast.Name)
                and item.target.id not in INJECTED_ARGUMENTS
                and not item.target.id.startswith("_")
                and not item.target.id.startswith("model_")
                and not (item.annotation is not None and _text(item.annotation).startswith("ClassVar"))
            ]

    def resolved(name: str, seen: frozenset[str]) -> list[_Field]:
        if name in seen:
            return []
        fields: dict[str, _Field] = {}
        for base in bases.get(name, ()):
            if base in own:
                fields.update({field[0]: field for field in resolved(base, seen | {name})})
        fields.update({field[0]: field for field in own.get(name, ())})
        return list(fields.values())

    def closed(name: str, seen: frozenset[str]) -> bool:
        # Pydantic's default is `extra="ignore"`, so a model that never sets it accepts unknown
        # fields and dropping them is not an error the runtime would raise.
        if name in seen:
            return False
        if own_closed.get(name) is not None:
            return bool(own_closed[name])
        return any(closed(base, seen | {name}) for base in bases.get(name, ()) if base in own)

    return {name: _Model(resolved(name, frozenset()), closed(name, frozenset())) for name in own}


def _tool_functions(app_dir: Path) -> dict[str, list[_Field]]:
    """Every public function in the app's `tools/` → its parameters as (name, annotation, required)."""
    params: dict[str, list[_Field]] = {}
    for py in sorted((app_dir / "tools").glob("*.py")):
        if py.name.startswith("_") and py.name != "_meta_tools.py":
            continue
        try:
            tree = ast.parse(py.read_text())
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("_") or node.name == "register_meta_tools":
                continue
            positional = node.args.args
            required_positional = len(positional) - len(node.args.defaults)
            entries = [(arg.arg, arg.annotation, index < required_positional) for index, arg in enumerate(positional)]
            entries += [
                (arg.arg, arg.annotation, default is None)
                for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True)
            ]
            params[node.name] = entries
    return params


def call_contracts(app_dir: Path) -> dict[str, tuple]:
    """Function name → its argument contract, for every public function in the app's `tools/`."""
    models = _model_fields(app_dir)
    return {
        tool: tuple(
            (name, required, _descriptor(annotation, models, 0))
            for name, annotation, required in params
            if name not in INJECTED_ARGUMENTS
        )
        for tool, params in _tool_functions(app_dir).items()
    }


def _structure(schema: Any) -> Any:
    """A JSON schema without its prose: the `description` keyword is dropped, a property that
    happens to be named "description" is kept. The catalog answers what a call may contain; the
    words a model reads stay in the golden record."""
    if isinstance(schema, list):
        return [_structure(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key == "description":
            continue
        if key in ("properties", "$defs", "definitions") and isinstance(value, dict):
            out[key] = {name: _structure(sub) for name, sub in value.items()}
        else:
            out[key] = _structure(value)
    return out


def _jsonable(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    return value


def build_catalog(golden_dir: Path = GOLDEN_DIR, apps_dir: Path = APPS_DIR) -> dict[str, Any]:
    """The catalog as it should be shipped, from the freeze golden and the apps' source."""
    apps: dict[str, Any] = {}
    for app_type, server in APP_SERVERS.items():
        golden = json.loads((golden_dir / f"{app_type}.json").read_text(encoding="utf-8"))
        if golden["server"] != server:
            raise SystemExit(f"golden/{app_type}.json records server {golden['server']!r}, the catalog says {server!r}")
        schemas = {tool["name"]: tool["inputSchema"] for tool in golden["tools"]}
        contracts = call_contracts(apps_dir / app_type)
        unread = [name for name in golden["tool_order"] if name not in contracts]
        if unread:
            raise SystemExit(
                f"src/coworker_bench/environment/apps/{app_type} serves {unread} but no public function in tools/ has that name"
            )
        apps[app_type] = {
            "server": server,
            "tools": [
                {"name": name, "inputSchema": _structure(schemas[name]), "call": _jsonable(contracts[name])}
                for name in golden["tool_order"]
            ],
        }
    return {
        "about": "Generated by coworker_bench.task.tool_catalog_build from tests/tool_surface/golden "
        "and src/coworker_bench/environment/apps/. Do not edit by hand.",
        "apps": apps,
    }


def render(catalog: dict[str, Any]) -> str:
    """Valid JSON with one tool per line, so a changed tool shows as one changed line in a diff."""

    def line(value: Any) -> str:
        return json.dumps(value, sort_keys=True, ensure_ascii=False)

    apps = []
    for app_type, app in catalog["apps"].items():
        tools = ",\n".join(
            f'    {{"name": {line(tool["name"])}, "call": {line(tool["call"])}, '
            f'"inputSchema": {line(tool["inputSchema"])}}}'
            for tool in app["tools"]
        )
        apps.append(f'  {line(app_type)}: {{"server": {line(app["server"])}, "tools": [\n{tools}\n  ]}}')
    return '{\n "about": ' + line(catalog["about"]) + ',\n "apps": {\n' + ",\n".join(apps) + "\n }\n}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Regenerate or check the shipped tool catalog.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help=f"rewrite {CATALOG_PATH.name}")
    mode.add_argument("--check", action="store_true", help=f"exit 1 if {CATALOG_PATH.name} is stale")
    args = parser.parse_args(argv)
    current = render(build_catalog())
    if args.write:
        CATALOG_PATH.write_text(current, encoding="utf-8")
        print(f"wrote {CATALOG_PATH}")
        return 0
    if CATALOG_PATH.read_text(encoding="utf-8") != current:
        print(f"{CATALOG_PATH.name} is stale; run with --write and review the diff", file=sys.stderr)
        return 1
    print(f"{CATALOG_PATH.name} is current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

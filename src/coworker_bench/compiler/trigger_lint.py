"""The trigger lint: every coordinator trigger condition must be satisfiable.

For each event selector and action in a compiled coordinator config, resolves the named tool's real parameter
schema and checks that each `argument_conditions[].path` can exist on it. This catches a dead lane, such as a
reply-mail lane conditioned on `input.to_email` when the reply tools have no such field.

Findings:
  ERROR unknown-tool    — selector/action names a tool no server serves
  ERROR impossible-path — a condition path that cannot exist on the tool's input schema
  WARN  optional-field  — a condition on a non-required field; it silently fails to match when the caller omits it

Tools and input schemas come from the tool catalog (`coworker_bench.task.tool_catalog`); no app runs. Compile
runs this on every coordinator config (`compiler.coordinator`): an ERROR raises `TriggerLintError`, a WARN is
printed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from coworker_bench.task import tool_catalog
from coworker_bench.task.tool_vocabulary import TIME_TOOLS

# Fields the coordinator middleware stamps onto observed calls (middleware.py): absent from the tools' input
# schemas but always matchable.
_COORDINATOR_STAMPED = {"resolved_recipients", "caller_actor_id"}


@dataclass
class Finding:
    level: str  # "ERROR" | "WARN"
    kind: str  # no-tools | unknown-tool | impossible-path | optional-field
    event_id: str
    message: str

    def __str__(self):
        return f"[{self.level}] {self.event_id}: {self.message}"


class TriggerLintError(ValueError):
    """A compiled config with a trigger or event that can never work. `findings` holds each ERROR."""

    def __init__(self, findings: list[Finding]):
        self.findings = findings
        super().__init__(
            f"{len(findings)} event(s) or trigger(s) can never work:\n"
            + "\n".join(f"  {f.event_id}: {f.message}" for f in findings)
        )


def _deref(schema: dict, defs: dict) -> dict:
    if "$ref" in schema:
        name = schema["$ref"].split("/")[-1]
        return defs.get(name, {})
    return schema


def _walk_path(schema: dict, defs: dict, path: list[str]) -> tuple[bool, bool]:
    """Can `path` exist under `schema`? → (exists, required_all_the_way)."""
    node, required = _deref(schema, defs), True
    for key in path:
        # Optional[X] / unions: a path exists if it exists in ANY variant; required if in all
        variants = node.get("anyOf") or node.get("oneOf") or node.get("allOf")
        if variants:
            results = [_walk_path(_deref(v, defs), defs, [key]) for v in variants]
            hits = [r for r in results if r[0]]
            if not hits:
                return False, False
            required = required and all(r[1] for r in results if r[0]) and len(hits) == len(results)
            # descend: retry the FULL remaining path in the first matching variant
            rest = path[path.index(key) :]
            for v in variants:
                ok, req = _walk_path(_deref(v, defs), defs, rest)
                if ok:
                    return ok, required and req
            return False, False
        if node.get("type") == "array":
            node = _deref(node.get("items") or {}, defs)
        props = node.get("properties") or {}
        if key not in props:
            # open-ended objects (additionalProperties / untyped dict) can't be verified → exists
            ap = node.get("additionalProperties")
            if ap or ("properties" not in node and node.get("type", "object") == "object"):
                return True, False
            return False, False
        required = required and key in (node.get("required") or [])
        node = _deref(props[key], defs)
    return True, required


def _check_path(schema: dict, path: list[str]) -> tuple[bool, bool]:
    """A condition path against a tool's input schema → (exists, required).

    A path of one name only asks whether the tool takes that argument, and counts as required.
    """
    if not path or path[0] in _COORDINATOR_STAMPED:
        return True, True  # the middleware sets these on every observed call
    head, rest = path[0], path[1:]
    arguments = schema.get("properties") or {}
    if head not in arguments:
        return False, False
    if not rest:
        return True, True
    return _walk_path(arguments[head], {}, rest)


def _trigger_selectors(trigger: dict):
    """Every selector in a trigger, descending through `and`/`or` branches."""
    sel = trigger.get("selector")
    if sel:
        yield sel
    for child in trigger.get("triggers") or []:
        yield from _trigger_selectors(child)


def _literal_arg_paths(arguments: dict, _prefix: tuple[str, ...] = ()) -> list[list[str]]:
    """Every path to a leaf in a scripted action's literal arguments. A list is a leaf.

    Top-level keys alone are vacuous for a tool whose input is one wrapper object: a typo inside it would never
    be resolved, the call fails at run time, and the event still counts as fired."""
    paths: list[list[str]] = []
    for key, value in (arguments or {}).items():
        here = (*_prefix, str(key))
        if isinstance(value, dict) and value:
            paths.extend(_literal_arg_paths(value, here))
        else:
            paths.append(list(here))
    return paths


def lint_config(config: dict, tools: Mapping[str, dict] | None = None) -> list[Finding]:
    """Lint every event trigger selector + action tool reference in a coordinator config.
    `tools` (tool name → input schema) replaces the catalog, for hermetic tests."""
    if tools is None:
        tools = {name: tool_catalog.input_schema(name) for name in tool_catalog.served_tools()}
    if not tools:
        return [Finding("ERROR", "no-tools", "-", "no MCP tool definitions were found to lint against")]
    findings: list[Finding] = []

    def check_tool_ref(event_id: str, tool_name: str, cond_paths: list[list[str]], *, action: bool = False):
        """`action`: the paths are a scripted call's own arguments, not a trigger's conditions.
        The event sets those itself, so an optional one is never "unmatched"; only a path the
        tool does not take is a problem (the call fails when the event runs)."""
        if tool_name in TIME_TOOLS:
            return
        if tool_name not in tools:
            findings.append(
                Finding("ERROR", "unknown-tool", event_id, f"tool '{tool_name}' is not defined by any server")
            )
            return
        schema = tools[tool_name]
        for path in cond_paths:
            exists, required = _check_path(schema, [str(p) for p in path])
            dotted = ".".join(str(p) for p in path)
            if not exists and action:
                findings.append(
                    Finding(
                        "ERROR",
                        "impossible-path",
                        event_id,
                        f"argument '{dotted}' is not taken by '{tool_name}' "
                        f"(params: {_argument_names(tool_name, schema)}), "
                        f"so this call fails every time the event runs",
                    )
                )
            elif not exists:
                findings.append(
                    Finding(
                        "ERROR",
                        "impossible-path",
                        event_id,
                        f"condition path '{dotted}' cannot exist on '{tool_name}' "
                        f"(params: {_argument_names(tool_name, schema)}) — "
                        f"this condition can NEVER match",
                    )
                )
            elif not required and not action:
                findings.append(
                    Finding(
                        "WARN",
                        "optional-field",
                        event_id,
                        f"condition path '{dotted}' on '{tool_name}' is optional — "
                        f"unmatched whenever the caller omits it",
                    )
                )

    for ev in config.get("events") or []:
        eid = ev.get("event_id", "?")
        for sel in _trigger_selectors(ev.get("trigger") or {}):
            paths = [c.get("path") or [] for c in sel.get("argument_conditions") or []]
            for tool_name in ([sel["tool_name"]] if sel.get("tool_name") else []) + (sel.get("tool_names") or []):
                check_tool_ref(eid, tool_name, paths)
        for act in ev.get("actions") or []:
            if act.get("type") == "call_mcp_tool" and act.get("tool_name"):
                # Lint every LEAF path; see `_literal_arg_paths` for why top-level keys alone
                # check nothing.
                check_tool_ref(
                    f"{eid}/{act.get('action_id', 'action')}",
                    act["tool_name"],
                    _literal_arg_paths(act.get("arguments") or {}),
                    action=True,
                )
    return findings


def _argument_names(tool_name: str, schema: dict) -> str:
    """The tool's top-level arguments, in the order its function declares them."""
    contract = tool_catalog.call_parameters().get(tool_name)
    names = [name for name, _, _ in contract] if contract is not None else list(schema.get("properties") or {})
    return ", ".join(names)

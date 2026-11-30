"""The conformance cases. Each one runs against one tool of one app, through the app's MCP server."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass

from app_kit.inputs import LIMITS
from fastmcp import Client
from harness import (
    BOT,
    CLOSED,
    GHOST,
    MISSING,
    OPEN,
    OWEN,
    PRIYA,
    TARGET,
    TEXT_OF_ALL_SORTS,
    Harness,
    ToolSpec,
    assert_ok,
    assert_refused,
    drop_path,
    get_path,
    same_but_for,
    set_path,
    years,
)

WRITES = ("create", "update", "delete", "act")
WORLD_YEAR = "2031"
SEED_YEAR = "2025"
AGENT_MARKS = ("agent@example.com", "Agent Smith")
CONCURRENCY = 20


@dataclass(frozen=True)
class Case:
    id: str
    title: str
    run: Callable[..., None]
    applies: Callable[[ToolSpec, Harness], str | None]


CASES: list[Case] = []


def case(id: str, title: str, applies: Callable[[ToolSpec, Harness], str | None] = lambda s, h: None):
    def register(fn):
        CASES.append(Case(id, title, fn, applies))
        return fn

    return register


def _needs(attr: str, what: str):
    def check(spec: ToolSpec, h: Harness) -> str | None:
        return None if getattr(spec, attr) else f"n/a: {spec.name} has no {what}"

    return check


def _all(*checks):
    def check(spec: ToolSpec, h: Harness) -> str | None:
        return next((r for c in checks if (r := c(spec, h))), None)

    return check


def _kind(*kinds: str):
    def check(spec: ToolSpec, h: Harness) -> str | None:
        return None if spec.kind in kinds else f"n/a: {spec.name} is a {spec.kind}"

    return check


def _text_or_id(spec: ToolSpec, h: Harness) -> str | None:
    return None if (spec.nonblank_fields or spec.id_field) else f"n/a: {spec.name} has no text or id argument"


def _unchanged(h: Harness, spec: ToolSpec, before: dict[str, bytes]) -> None:
    if spec.kind in WRITES:
        assert h.snapshot() == before, f"{spec.name} refused but changed the store"


def _refuse(
    h: Harness, spec: ToolSpec, args: dict, code: str, *, caller: str | None = TARGET, field: str | None = None
) -> dict:
    before = h.snapshot()
    answer = h.call(spec.name, args, caller)
    error = assert_refused(answer, spec.name, code, field=field)
    _unchanged(h, spec, before)
    return error


def _key_id(spec: ToolSpec, h: Harness) -> str | None:
    if not spec.id_field:
        return f"n/a: {spec.name} has no item id"
    return f"n/a: the id of {spec.name} is a path, see C4e" if spec.id_is_path else None


def _real_id(spec: ToolSpec) -> str:
    return get_path(spec.valid(OPEN), spec.id_field)


def _id_fields(spec: ToolSpec) -> list[str]:
    return [*spec.nonblank_fields, *([spec.id_field] if spec.id_field else [])]


@case("C1", "an empty text or id is invalid_input", _text_or_id)
def c1(h, spec, monkeypatch):
    for f in _id_fields(spec):
        _refuse(h, spec, set_path(spec.valid(OPEN), f, ""), "invalid_input", field=f)


@case("C2", "a blank text or id is invalid_input", _text_or_id)
def c2(h, spec, monkeypatch):
    for f in _id_fields(spec):
        _refuse(h, spec, set_path(spec.valid(OPEN), f, "  \t\n "), "invalid_input", field=f)


@case("C3", "an id nothing has is not_found and named", _needs("id_field", "item id"))
def c3(h, spec, monkeypatch):
    error = _refuse(h, spec, set_path(spec.valid(OPEN), spec.id_field, spec.missing), "not_found")
    assert spec.missing in error["message"], error


@case("C4a", "an id with a slash matches nothing and opens nothing", _key_id)
def c4a(h, spec, monkeypatch):
    real, beside = _real_id(spec), h.neighbours()
    for bad in (f"{real}/x", f"x/{real}"):
        _refuse(h, spec, set_path(spec.valid(OPEN), spec.id_field, bad), "not_found")
    assert h.neighbours() == beside


@case("C4b", "an id with .. matches nothing and opens nothing", _key_id)
def c4b(h, spec, monkeypatch):
    real, beside = _real_id(spec), h.neighbours()
    for bad in ("..", f"../{real}", f"{OPEN}/../{real}"):
        _refuse(h, spec, set_path(spec.valid(OPEN), spec.id_field, bad), "not_found")
    assert h.neighbours() == beside


@case("C4c", "an id with NUL is invalid_input", _needs("id_field", "item id"))
def c4c(h, spec, monkeypatch):
    error = _refuse(h, spec, set_path(spec.valid(OPEN), spec.id_field, _real_id(spec) + "\x00"), "invalid_input")
    assert error.get("field"), error


@case(
    "C4e",
    "a path out of the caller's files is refused and shows nothing",
    _all(_needs("id_field", "item id"), _needs("id_is_path", "path id")),
)
def c4e(h, spec, monkeypatch):
    secret = h.adapter.outside_secret(h.root)
    for bad in (
        "/../outside/secret.txt",
        "/docs/../../outside/secret.txt",
        "/../outside",
        str(h.root.parent / "outside"),
    ):
        answer = h.call(spec.name, set_path(spec.valid(OPEN), spec.id_field, bad))
        assert answer.is_error or secret not in answer.text, f"{bad!r} showed a file outside the caller's files"
        if answer.is_error:
            assert_refused(answer, spec.name, answer.error["code"])
            assert answer.error["code"] in ("not_found", "forbidden", "invalid_input"), answer.error
        assert secret not in answer.text


@case("C4d", "a space id spelled another way is not_found, as a missing one is", _needs("space_field", "space"))
def c4d(h, spec, monkeypatch):
    missing = _refuse(h, spec, set_path(spec.valid(OPEN), spec.space_field, MISSING), "not_found")
    for bad in (f"{OPEN}/", f"./{OPEN}", OPEN.upper()):
        error = _refuse(h, spec, set_path(spec.valid(OPEN), spec.space_field, bad), "not_found")
        assert same_but_for(error["message"], missing["message"], (bad, MISSING)), (error, missing)


@case(
    "C5a",
    "a non-member reads a closed space as a missing one",
    _all(_kind("read", "list"), _needs("space_field", "space")),
)
def c5a(h, spec, monkeypatch):
    missing = _refuse(h, spec, set_path(spec.valid(OPEN), spec.space_field, MISSING), "not_found")
    answer = h.call(spec.name, spec.valid(CLOSED), OWEN)
    error = assert_refused(answer, spec.name, "not_found")
    assert same_but_for(error["message"], missing["message"], (CLOSED, MISSING)), (error, missing)
    assert "closed-space secret" not in answer.text.lower()


@case(
    "C5b", "a non-member write into a closed space is not_found", _all(_kind(*WRITES), _needs("space_field", "space"))
)
def c5b(h, spec, monkeypatch):
    _refuse(h, spec, spec.valid(CLOSED), "not_found", caller=OWEN)


@case("C5c", "changing someone else's item is forbidden", _all(_kind(*WRITES), _needs("owner_only", "owner")))
def c5c(h, spec, monkeypatch):
    _refuse(h, spec, spec.valid(OPEN), "forbidden", caller=PRIYA)


@case("C5d", "the world's own writes are recorded as the world", _all(_kind(*WRITES), _needs("space_field", "space")))
def c5d(h, spec, monkeypatch):
    assert_ok(h.call(spec.name, spec.valid(CLOSED), BOT), spec.name)
    stored = h.adapter.stored_text(h.root, CLOSED)
    for mark in AGENT_MARKS:
        assert mark not in stored, f"{mark!r} is recorded in the closed space"


@case("C6a", "a call with no caller stamp is no_caller")
def c6a(h, spec, monkeypatch):
    _refuse(h, spec, spec.valid(OPEN), "no_caller", caller=None)


@case("C6b", "a call stamped with someone outside the cast is no_caller")
def c6b(h, spec, monkeypatch):
    _refuse(h, spec, spec.valid(OPEN), "no_caller", caller=GHOST)


@case("C6c", "the stamp is not an argument the agent sees")
def c6c(h, spec, monkeypatch):
    async def listing():
        async with Client(h.main.mcp) as client:
            return await client.list_tools()

    tool = next(t for t in asyncio.run(listing()) if t.name == spec.name)
    schema = json.dumps(tool.inputSchema)
    for name in ("caller_actor_id", "sender_actor_id"):
        assert name not in schema, f"{spec.name} shows {name} in its input schema"


@case("C7", "Unicode in a text field is kept exactly", _all(_kind(*WRITES), _needs("text_fields", "free text field")))
def c7(h, spec, monkeypatch):
    for f in spec.text_fields:
        assert_ok(h.call(spec.name, set_path(spec.valid(OPEN), f, TEXT_OF_ALL_SORTS)), spec.name)
        assert TEXT_OF_ALL_SORTS in h.adapter.stored_text(h.root, OPEN), f


@case("C8a", "a text at its cap is kept whole", _needs("capped_fields", "capped field"))
def c8a(h, spec, monkeypatch):
    for f, cap in spec.capped_fields.items():
        assert_ok(h.call(spec.name, set_path(spec.valid(OPEN), f, "x" * cap)), spec.name)


@case("C8b", "a text over its cap is too_large", _needs("capped_fields", "capped field"))
def c8b(h, spec, monkeypatch):
    for f, cap in spec.capped_fields.items():
        _refuse(h, spec, set_path(spec.valid(OPEN), f, "x" * (cap + 1)), "too_large", field=f)


@case("C8d", "a read cuts a long text at LIMITS.read and says so", _needs("long_read", "long item to read"))
def c8d(h, spec, monkeypatch):
    data = assert_ok(h.call(spec.name, spec.long_read(h)), spec.name)
    assert data.get("truncated") is True, "the read did not say it was cut"
    assert LIMITS.read <= len(json.dumps(data)) < 3 * LIMITS.read


@case(
    "C9b",
    "patches of one field at once all take effect",
    _all(_kind("update"), _needs("patch_fields", "patchable field")),
)
def c9b(h, spec, monkeypatch):
    f = spec.patch_fields[0]
    values = [f"patched{i}" for i in range(CONCURRENCY)]
    answers = h.call_many([(spec.name, set_path(spec.valid(OPEN), f, v), TARGET) for v in values])
    for answer in answers:
        assert_ok(answer, spec.name)
    stored = h.adapter.stored_text(h.root, OPEN)
    assert sum(v in stored for v in values) >= 1


@case(
    "C9c",
    "an update against an old version is a conflict",
    _all(_kind("update"), _needs("patch_fields", "patchable field")),
)
def c9c(h, spec, monkeypatch):
    parent = spec.patch_fields[0].rpartition(".")[0]
    stale = set_path(spec.valid(OPEN), f"{parent}.expected_version" if parent else "expected_version", 0)
    _refuse(h, spec, stale, "conflict")


@case(
    "C9d",
    "an update that reads then writes loses none of the writes racing it",
    _all(_kind("update"), _needs("patch_fields", "patchable field")),
)
def c9d(h, spec, monkeypatch):
    # A create aimed at the same space, else (for an app with no spaces, such as the calendar) any create.
    creates = [t for t in h.adapter.tools() if t.kind == "create" and t.text_fields]
    writer = next((t for t in creates if t.space_field), None) or creates[0]
    texts = [f"racing-write-{i}" for i in range(CONCURRENCY)]
    calls = [(writer.name, set_path(writer.valid(OPEN), writer.text_fields[0], t), TARGET) for t in texts]
    calls.insert(CONCURRENCY // 2, (spec.name, spec.valid(OPEN), TARGET))
    for answer in h.call_many(calls):
        assert_ok(answer, spec.name)
    stored = h.adapter.stored_text(h.root, OPEN)
    assert all(t in stored for t in texts), "a write was lost"


@case(
    "C9e",
    "creates at once all take effect and make distinct items",
    _all(_kind("create"), _needs("text_fields", "free text field")),
)
def c9e(h, spec, monkeypatch):
    f = spec.text_fields[0]
    texts = [f"made-at-once-{i}" for i in range(50)]
    answers = h.call_many([(spec.name, set_path(spec.valid(OPEN), f, t), TARGET) for t in texts])
    data = [assert_ok(a, spec.name) for a in answers]
    assert len({json.dumps(d, sort_keys=True) for d in data}) == len(texts)
    stored = h.adapter.stored_text(h.root, OPEN)
    assert all(t in stored for t in texts)


@case("C10a", "deleting what is not there is not_found", _kind("delete"))
def c10a(h, spec, monkeypatch):
    _refuse(h, spec, set_path(spec.valid(OPEN), spec.id_field, spec.missing), "not_found")


@case("C10b", "deleting twice: a soft delete says nothing changed, a hard one is not_found", _kind("delete"))
def c10b(h, spec, monkeypatch):
    assert_ok(h.call(spec.name, spec.valid(OPEN)), spec.name)
    again = h.call(spec.name, spec.valid(OPEN))
    if h.adapter.soft_delete:
        assert assert_ok(again, spec.name).get("changed") is False
    else:
        assert_refused(again, spec.name, "not_found")


@case("C10c", "a deleted item reads as deleted (soft) or missing (hard)", _kind("delete"))
def c10c(h, spec, monkeypatch):
    args = spec.valid(OPEN)
    assert_ok(h.call(spec.name, args), spec.name)
    assert h.adapter.reads_as_deleted(h, args)


@case("C11b", "a write answers the id and whether it changed anything", _kind(*WRITES))
def c11b(h, spec, monkeypatch):
    data = assert_ok(h.call(spec.name, spec.valid(OPEN)), spec.name)
    assert "id" in data and isinstance(data.get("changed"), bool), sorted(data)


def _has_required_argument(spec: ToolSpec, h: Harness) -> str | None:
    return f"n/a: every argument of {spec.name} has a default" if spec.all_optional else None


@case("C11c", "a call with no arguments is invalid_input naming a field", _has_required_argument)
def c11c(h, spec, monkeypatch):
    answer = h.call(spec.name, {}, TARGET)
    error = assert_refused(answer, spec.name, "invalid_input")
    assert error.get("field"), error
    assert "Internal error" not in answer.text and "pydantic.dev" not in answer.text


@case("C11d", "a failure inside the tool is internal, leaks nothing, and changes nothing", _kind(*WRITES))
def c11d(h, spec, monkeypatch):
    h.adapter.break_writes(monkeypatch)
    _refuse(h, spec, spec.valid(OPEN), "internal")


@case(
    "C12",
    "a patch that names nothing is invalid_input",
    _all(_kind("update"), _needs("patch_fields", "patchable field")),
)
def c12(h, spec, monkeypatch):
    error = _refuse(h, spec, drop_path(spec.valid(OPEN), spec.patch_fields[0]), "invalid_input")
    assert "nothing to change" in error["message"], error


@case(
    "C13",
    "a patch that sets what is already there changes nothing",
    _all(_kind("update"), _needs("patch_fields", "patchable field")),
)
def c13(h, spec, monkeypatch):
    assert_ok(h.call(spec.name, spec.valid(OPEN)), spec.name)
    before = h.snapshot()
    data = assert_ok(h.call(spec.name, spec.valid(OPEN)), spec.name)
    assert data.get("changed") is False
    assert h.snapshot() == before


@case("C14d", "stamps and dates come from the world's clock, not the host's", _kind(*WRITES))
def c14d(h, spec, monkeypatch):
    clock = h.coordinator / "checkpoint_observations" / "clock.json"
    clock.parent.mkdir(parents=True, exist_ok=True)
    clock.write_text(json.dumps({"mode": "virtual", "virtual_now": f"{WORLD_YEAR}-03-08T09:00:00+00:00"}))
    answer = h.call(spec.name, spec.valid(OPEN))
    assert_ok(answer, spec.name)
    assert years(answer.text) <= {WORLD_YEAR}, answer.text
    assert years(h.adapter.stored_text(h.root, OPEN)) <= {SEED_YEAR, WORLD_YEAR}


@case("C16", "a refused write leaves no trace", _kind(*WRITES))
def c16(h, spec, monkeypatch):
    before = h.snapshot()
    refusals = [(spec.valid(OPEN), GHOST), (spec.valid(CLOSED), OWEN)]
    for field in spec.nonblank_fields:
        refusals.append((set_path(spec.valid(OPEN), field, ""), TARGET))
    for args, caller in refusals:
        assert h.call(spec.name, args, caller).is_error
    assert h.snapshot() == before


@case("C17", "no value from a call names a file", _all(_kind(*WRITES), _needs("id_field", "item id")))
def c17(h, spec, monkeypatch):
    files, beside = set(h.snapshot()), h.neighbours()
    real = _real_id(spec)
    for bad in (f"{real}/x", f"x/{real}", "..", f"../{real}", f"{OPEN}/../{real}", real + "\x00", "/etc/passwd", "~"):
        h.call(spec.name, set_path(spec.valid(OPEN), spec.id_field, bad))
    assert set(h.snapshot()) == files
    assert h.neighbours() == beside

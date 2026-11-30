"""app_kit.tool, caller and envelope_validation, through a real FastMCP client."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import threading
from pathlib import Path
from typing import Annotated

import pytest

pytest.importorskip("fastmcp")
from fastmcp import Client, FastMCP
from pydantic import BaseModel, ConfigDict, Field, computed_field

SHARED = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "environment" / "apps" / "_shared"
sys.path[:0] = [str(SHARED / "app_kit"), str(SHARED / "world_contract")]
from annotated_types import MaxLen  # noqa: E402
from app_kit.caller import (  # noqa: E402
    CALLER_ARG,
    CallerMiddleware,
    calling_as,
    current_actor_id,
    require_actor_id,
)
from app_kit.inputs import LIMITS, Email, IdArg, Line, NonBlank  # noqa: E402
from app_kit.tool import Picture, Refusal, envelope_schema, kit_tool, refusal_result, register  # noqa: E402
from world_contract.envelope import ERROR_CODES, outcome  # noqa: E402


class Posted(BaseModel):
    id: str
    changed: bool
    note: str | None = None


class Inner(BaseModel):
    n: int


class Nested(BaseModel):
    items: list[Inner]


class Aliased(BaseModel):
    from_: str = Field(alias="from")


class Computed(BaseModel):
    """Dumps a field that it does not accept back."""

    model_config = ConfigDict(extra="forbid")
    a: int

    @computed_field
    @property
    def double(self) -> int:
        return self.a * 2


def build(*, enforce: bool | None = None) -> FastMCP:
    mcp = FastMCP("t")
    if enforce is not None:
        mcp.add_middleware(CallerMiddleware(enforce=enforce))

    @kit_tool(data=Posted)
    def post(
        channel_id: IdArg,
        text: Annotated[Line, NonBlank],
        to: Annotated[list[Email], MaxLen(LIMITS.list)] | None = None,
    ) -> Posted:
        """Post."""
        if channel_id == "gone":
            raise Refusal("not_found", "No such channel.", field="channel_id")
        if channel_id == "boom":
            raise RuntimeError("/srv/secret/path.db is locked")
        if channel_id == "wrong":
            return {"id": "x"}  # type: ignore[return-value]
        return Posted(id=f"post_{text}", changed=True)

    @kit_tool(data=Posted)
    async def post_async(channel_id: IdArg) -> Posted:
        if channel_id == "gone":
            raise Refusal("forbidden", "Not yours.")
        return Posted(id="a1", changed=False)

    @kit_tool(data=Nested, render=lambda d: f"{len(d.items)} items")
    def nested() -> Nested:
        return Nested(items=[Inner(n=1), Inner(n=2)])

    @kit_tool(data=Posted)
    def whoami() -> Posted:
        return Posted(id=require_actor_id(), changed=False, note=str(current_actor_id()))

    @kit_tool(data=Aliased)
    def aliased() -> Aliased:
        return Aliased(**{"from": "a@b.test"})

    @kit_tool(data=Posted)
    def inner_bug() -> Posted:
        Inner.model_validate({"n": "not a number"})
        raise AssertionError("unreachable")

    @mcp.tool
    def plain_bug() -> str:
        Inner.model_validate({"n": "not a number"})
        return "unreachable"

    for fn in (post, post_async, nested, whoami, aliased, inner_bug):
        register(mcp, fn)
    return mcp


async def call(mcp: FastMCP, name: str, **args):
    async with Client(mcp) as client:
        return await client.call_tool(name, args, raise_on_error=False)


def test_a_call_that_took_effect_answers_the_envelope_and_text():
    result = asyncio.run(call(build(), "post", channel_id="c1", text="hi"))
    assert result.is_error is False
    assert result.structured_content == {
        "ok": True,
        "data": {"id": "post_hi", "changed": True, "note": None},
        "error": None,
    }
    assert json.loads(result.content[0].text) == result.structured_content["data"]
    assert outcome("t_post", result.structured_content, result.content[0].text).id == "post_hi"


def test_a_refusal_is_an_error_result_with_the_envelope():
    result = asyncio.run(call(build(), "post", channel_id="gone", text="hi"))
    assert result.is_error is True
    assert result.structured_content == {
        "ok": False,
        "data": None,
        "error": {"code": "not_found", "message": "No such channel.", "field": "channel_id"},
    }
    assert result.content[0].text == "Error (not_found): No such channel."
    seen = outcome("t_post", result.structured_content, result.content[0].text)
    assert (seen.ok, seen.code) == (False, "not_found")


def test_an_async_body_is_awaited_and_refuses_the_same_way():
    ok = asyncio.run(call(build(), "post_async", channel_id="c"))
    assert ok.structured_content["data"] == {"id": "a1", "changed": False, "note": None}
    no = asyncio.run(call(build(), "post_async", channel_id="gone"))
    assert no.is_error and no.structured_content["error"] == {"code": "forbidden", "message": "Not yours."}


def test_any_other_exception_is_internal_and_leaks_nothing():
    result = asyncio.run(call(build(), "post", channel_id="boom", text="hi"))
    assert result.is_error
    error = result.structured_content["error"]
    assert error["code"] == "internal"
    assert "secret" not in json.dumps(result.structured_content) + result.content[0].text
    assert "RuntimeError" in error["message"]


def test_an_answer_in_the_wrong_shape_is_internal():
    result = asyncio.run(call(build(), "post", channel_id="wrong", text="hi"))
    assert result.is_error and result.structured_content["error"]["code"] == "internal"


def test_render_makes_the_text_and_the_envelope_still_carries_the_data():
    result = asyncio.run(call(build(), "nested"))
    assert result.content[0].text == "2 items"
    assert result.structured_content["data"] == {"items": [{"n": 1}, {"n": 2}]}


def test_the_tool_schema_is_the_envelope_with_the_data_model_inside():
    async def schemas():
        async with Client(build()) as client:
            return {t.name: t for t in await client.list_tools()}

    tools = asyncio.run(schemas())
    out = tools["nested"].outputSchema
    assert out["required"] == ["ok", "data", "error"]
    assert '"n"' in json.dumps(out)  # the nested model's field is in the schema, inlined or by $defs
    assert ("$ref" not in json.dumps(out)) or "$defs" in out
    assert set(out["properties"]["error"]["anyOf"][0]["properties"]["code"]["enum"]) == ERROR_CODES
    assert "Inner" in envelope_schema(Nested)["$defs"]
    assert "caller_actor_id" not in tools["post"].inputSchema["properties"]
    assert tools["post"].inputSchema["required"] == ["channel_id", "text"]


@pytest.mark.parametrize(
    "args,code,field",
    [
        ({"channel_id": "", "text": "hi"}, "invalid_input", "channel_id"),
        ({"channel_id": "c", "text": "  "}, "invalid_input", "text"),
        ({"channel_id": "c", "text": "a\nb"}, "invalid_input", "text"),
        ({"channel_id": "c", "text": "x" * 999}, "too_large", "text"),
        ({"channel_id": "c", "text": "hi", "to": ["nobody"]}, "invalid_input", "to.0"),
        ({"channel_id": "c", "text": "hi", "to": ["a@b.test"] * 1001}, "too_large", "to"),
        ({"text": "hi"}, "invalid_input", "channel_id"),
    ],
)
def test_a_bad_argument_is_an_invalid_input_refusal_naming_the_field(args, code, field):
    result = asyncio.run(call(build(), "post", **args))
    assert result.is_error is True
    error = result.structured_content["error"]
    assert (error["code"], error["field"]) == (code, field)
    text = result.content[0].text
    assert text.startswith(f"Error ({code}): ")
    assert "pydantic.dev" not in text and "\n" not in text


def test_the_validation_middleware_is_added_once():
    mcp = build()
    from app_kit.envelope_validation import EnvelopeValidationMiddleware

    assert sum(isinstance(m, EnvelopeValidationMiddleware) for m in mcp.middleware) == 1


def test_a_function_that_is_not_a_kit_tool_cannot_be_registered():
    with pytest.raises(TypeError):
        register(FastMCP("t"), lambda: None)


def test_refusal_rejects_an_unknown_code():
    with pytest.raises(ValueError):
        Refusal("nope", "x")  # type: ignore[arg-type]
    assert refusal_result("conflict", "stale").structured_content["error"] == {"code": "conflict", "message": "stale"}


class Shown(BaseModel):
    path: str
    size: int


def test_a_picture_answers_the_envelope_and_the_image_after_the_text():
    mcp = FastMCP("t")
    png = b"\x89PNG\r\n\x1a\nfake"

    @kit_tool(data=Shown)
    def look(path: IdArg) -> Shown:
        if path == "gone":
            raise Refusal("not_found", "No such image.", field="path")
        return Picture(Shown(path=path, size=len(png)), png, "image/png")

    register(mcp, look)
    ok = asyncio.run(call(mcp, "look", path="a.png"))
    assert ok.is_error is False
    assert ok.structured_content == {"ok": True, "data": {"path": "a.png", "size": len(png)}, "error": None}
    text, image = ok.content
    assert json.loads(text.text) == {"path": "a.png", "size": len(png)}
    assert image.type == "image" and image.mimeType == "image/png"
    assert base64.b64decode(image.data) == png
    no = asyncio.run(call(mcp, "look", path="gone"))
    assert no.is_error and [c.type for c in no.content] == ["text"]
    assert no.structured_content["error"]["code"] == "not_found"


def test_sync_bodies_run_one_at_a_time():
    mcp = FastMCP("t")
    inside, peak, lock = 0, 0, threading.Lock()

    @kit_tool(data=Posted)
    def slow() -> Posted:
        nonlocal inside, peak
        with lock:
            inside += 1
            peak = max(peak, inside)
        threading.Event().wait(0.01)
        with lock:
            inside -= 1
        return Posted(id="s", changed=False)

    register(mcp, slow)

    async def run():
        async with Client(mcp) as client:
            await asyncio.gather(*(client.call_tool("slow", {}) for _ in range(8)))

    asyncio.run(run())
    assert peak == 1


def test_the_stamp_is_taken_off_before_validation_and_bound_for_the_call():
    mcp = build(enforce=False)
    result = asyncio.run(call(mcp, "whoami", **{CALLER_ARG: "priya_vca"}))
    assert result.is_error is False
    assert result.structured_content["data"] == {"id": "priya_vca", "changed": False, "note": "priya_vca"}
    assert current_actor_id() is None  # not left bound after the call


def test_without_enforcement_a_call_with_no_stamp_runs_unbound():
    result = asyncio.run(call(build(enforce=False), "post_async", channel_id="c"))
    assert result.is_error is False
    who = asyncio.run(call(build(enforce=False), "whoami"))
    assert who.is_error and who.structured_content["error"]["code"] == "no_caller"


@pytest.mark.parametrize("stamp", [None, "", "  ", 5])
def test_with_enforcement_a_call_with_no_usable_stamp_is_no_caller(stamp):
    args = {} if stamp is None else {CALLER_ARG: stamp}
    result = asyncio.run(call(build(enforce=True), "post_async", channel_id="c", **args))
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "no_caller"


def test_a_stamp_that_names_no_one_the_app_knows_is_no_caller_but_the_world_is_known():
    mcp = FastMCP("t")
    mcp.add_middleware(CallerMiddleware(known=lambda actor: actor == "priya_vca"))

    @kit_tool(data=Posted)
    def whoami() -> Posted:
        return Posted(id=require_actor_id(), changed=False)

    register(mcp, whoami)
    for actor in ("priya_vca", "coordinator", "coordinator__newswire"):
        assert asyncio.run(call(mcp, "whoami", **{CALLER_ARG: actor})).structured_content["data"]["id"] == actor
    ghost = asyncio.run(call(mcp, "whoami", **{CALLER_ARG: "ghost_vca"}))
    assert ghost.is_error and ghost.structured_content["error"]["code"] == "no_caller"


def test_enforcement_is_on_by_default():
    mcp = FastMCP("t")
    mcp.add_middleware(CallerMiddleware())

    @kit_tool(data=Posted)
    def anyone() -> Posted:
        return Posted(id="x", changed=False)

    register(mcp, anyone)
    assert asyncio.run(call(mcp, "anyone")).structured_content["error"]["code"] == "no_caller"


def test_with_enforcement_a_stamped_call_runs():
    result = asyncio.run(call(build(enforce=True), "post_async", channel_id="c", **{CALLER_ARG: "a"}))
    assert result.is_error is False


def test_the_stamp_is_the_server_s_not_the_next_call_s():
    mcp = build(enforce=False)

    async def run():
        async with Client(mcp) as client:
            first = await client.call_tool("whoami", {CALLER_ARG: "a"})
            second = await client.call_tool("whoami", raise_on_error=False)
            return first, second

    first, second = asyncio.run(run())
    assert first.structured_content["data"]["id"] == "a"
    assert second.is_error


def test_calling_as_binds_and_restores_even_on_error():
    assert current_actor_id() is None
    with calling_as("a"):
        assert current_actor_id() == "a" and require_actor_id() == "a"
        with calling_as("b"):
            assert current_actor_id() == "b"
        assert current_actor_id() == "a"
    with pytest.raises(RuntimeError), calling_as("c"):
        raise RuntimeError
    assert current_actor_id() is None
    with pytest.raises(Refusal) as info:
        require_actor_id()
    assert info.value.code == "no_caller"


def test_an_aliased_output_field_is_answered_by_its_alias_and_passes_the_output_schema():
    result = asyncio.run(call(build(), "aliased"))
    assert result.is_error is False
    assert result.structured_content["data"] == {"from": "a@b.test"}
    assert json.loads(result.content[0].text) == {"from": "a@b.test"}


def test_an_answer_that_does_not_round_trip_still_renders():
    seen = []

    @kit_tool(data=Computed, render=lambda d: seen.append(d) or f"double is {d.double}")
    def compute() -> Computed:
        return Computed(a=2)

    result = asyncio.run(compute())
    assert result.is_error is False
    assert result.content[0].text == "double is 4"
    assert result.structured_content["data"] == {"a": 2, "double": 4}
    assert len(seen) == 1 and isinstance(seen[0], Computed)


def test_an_internal_validation_error_in_a_tool_body_is_not_invalid_input():
    result = asyncio.run(call(build(), "inner_bug"))
    assert result.is_error is True
    error = result.structured_content["error"]
    assert error["code"] == "internal"
    assert "field" not in error
    assert "not a number" not in json.dumps(result.structured_content) + result.content[0].text


def test_the_middleware_leaves_an_internal_validation_error_from_a_plain_tool_alone():
    result = asyncio.run(call(build(), "plain_bug"))
    assert result.is_error is True
    assert result.structured_content is None
    assert not result.content[0].text.startswith("Error (")


def test_a_refusal_message_has_no_validator_prefix():
    result = asyncio.run(call(build(), "post", channel_id="c", text="hi", to=["nobody"]))
    message = result.structured_content["error"]["message"]
    assert "Value error" not in message and message.startswith("to.0: ")
    assert result.content[0].text.startswith("Error (invalid_input): to.0: ")


def test_a_stamp_that_cannot_be_an_id_is_refused_with_the_stamp_named():
    for stamp in ("x" * 300, "a\x00b"):
        result = asyncio.run(call(build(enforce=False), "whoami", **{CALLER_ARG: stamp}))
        assert result.is_error is True
        assert result.structured_content["error"]["code"] == "invalid_input"
        assert result.structured_content["error"]["field"] == CALLER_ARG

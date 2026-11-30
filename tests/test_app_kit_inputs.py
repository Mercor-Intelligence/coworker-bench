"""app_kit.inputs: the argument types."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import pytest

pytest.importorskip("pydantic")
from pydantic import BaseModel, ValidationError

SHARED = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "environment" / "apps" / "_shared"
sys.path[:0] = [str(SHARED / "app_kit"), str(SHARED / "world_contract")]
from app_kit.inputs import (  # noqa: E402
    LIMITS,
    Email,
    IdArg,
    Line,
    NonBlank,
    Text,
)


class Args(BaseModel):
    text: Text | None = None
    line: Line | None = None
    named: Annotated[Line, NonBlank] | None = None
    to: Email | None = None
    id: IdArg | None = None
    many: Annotated[list[int], __import__("annotated_types").MaxLen(LIMITS.list)] | None = None
    short: Annotated[Line, __import__("annotated_types").MaxLen(5)] | None = None


def refused(**kw) -> str:
    with pytest.raises(ValidationError) as info:
        Args(**kw)
    return "; ".join(e["msg"] for e in info.value.errors())


def test_text_keeps_newlines_and_tabs_exactly():
    assert Args(text="a\n\tb\r\n  c  ").text == "a\n\tb\r\n  c  "


@pytest.mark.parametrize("bad", ["a\x00b", "a\x01b", "a\x1bb"])
def test_text_refuses_controls_and_nul(bad):
    assert "control" in refused(text=bad)


def test_text_and_line_refuse_a_lone_surrogate():
    assert refused(text="a\ud800b")
    assert refused(line="a\ud800b")


def test_a_line_is_one_line():
    assert Args(line="a\tb").line == "a\tb"
    assert "one line" in refused(line="a\nb")
    assert "one line" in refused(line="a\rb")


def test_caps_come_from_limits():
    assert Args(line="x" * LIMITS.line).line
    with pytest.raises(ValidationError) as info:
        Args(line="x" * (LIMITS.line + 1))
    assert info.value.errors()[0]["type"] in ("string_too_long", "too_long")
    with pytest.raises(ValidationError) as info:
        Args(text="x" * (LIMITS.text + 1))
    assert info.value.errors()[0]["loc"] == ("text",)
    with pytest.raises(ValidationError) as info:
        Args(many=list(range(LIMITS.list + 1)))
    assert info.value.errors()[0]["type"] == "too_long"
    assert Args(many=list(range(LIMITS.list))).many


def test_a_tighter_cap_is_allowed():
    assert Args(short="12345").short == "12345"
    assert "at most 5" in refused(short="123456")


def test_non_blank_refuses_empty_and_whitespace_but_keeps_the_value():
    assert Args(named="  hi ").named == "  hi "
    assert "empty" in refused(named="")
    assert "empty" in refused(named=" \t ")


@pytest.mark.parametrize(
    "given,kept",
    [
        ("Priya@Corp.Test", "priya@corp.test"),
        ("Priya Nair <Priya@Corp.test>", "priya@corp.test"),
        ('"Nair, Priya" <p@corp.test>', "p@corp.test"),
    ],
)
def test_an_email_is_one_address_lowercased(given, kept):
    assert Args(to=given).to == kept


@pytest.mark.parametrize(
    "bad", ["", "nobody", "a@b.test, c@d.test", "a@", "@b.test", "a b@c.test", "a@b@c.test", "a@b.test\nbcc: x@y.test"]
)
def test_an_email_that_is_not_one_address_is_refused(bad):
    refused(to=bad)


def test_an_email_has_a_size_cap_checked_before_it_is_parsed():
    ok = "a" * 64 + "@" + "b" * 187 + ".t"  # 254 characters
    assert len(ok) == LIMITS.email and Args(to=ok).to == ok
    with pytest.raises(ValidationError) as info:
        Args(to="a" * 10_000 + "@corp.test")
    assert info.value.errors()[0]["type"] in ("string_too_long", "too_long")


def test_an_id_arg_is_checked_and_kept():
    assert Args(id="<m1@host>").id == "<m1@host>"
    assert "empty" in refused(id=" ")
    assert "control" in refused(id="a\x00")
    assert "longer" in refused(id="x" * 257)


def test_text_and_line_check_the_size_before_scanning_characters():
    for field, limit in (("text", LIMITS.text), ("line", LIMITS.line)):
        with pytest.raises(ValidationError) as info:
            Args(**{field: "x" * (limit + 1) + "\x00"})
        assert [e["type"] for e in info.value.errors()] == ["string_too_long"]

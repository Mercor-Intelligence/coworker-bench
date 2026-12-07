"""`check_id` refuses what cannot be an id and passes everything else unchanged; `new_id` is opaque."""

from __future__ import annotations

import pytest

from coworker_bench.environment.apps._shared.world_contract.world_contract.ids import (
    MAX_ID,
    InvalidId,
    check_id,
    new_id,
)


@pytest.mark.parametrize(
    "value",
    ["evt_1", "<abc@host>", "press_floor", "a/b", "../x", "x/../y", "Ünïcode", "with space", " padded ", "a" * MAX_ID],
)
def test_an_id_is_returned_unchanged(value):
    assert check_id(value, "id") == value


@pytest.mark.parametrize(
    "value,why",
    [
        (None, "text"),
        (7, "text"),
        (b"x", "text"),
        ("", "empty"),
        ("   ", "empty"),
        ("\t\n", "empty"),
        ("a" * (MAX_ID + 1), "longer"),
        ("a\x00b", "control"),
        ("a\nb", "control"),
        ("a\x1fb", "control"),
        ("a\x7fb", "control"),
        ("a\ud800b", "control"),
    ],
)
def test_a_value_that_cannot_be_an_id_is_refused_naming_the_field(value, why):
    with pytest.raises(InvalidId) as info:
        check_id(value, "request.channel_id")
    assert info.value.field == "request.channel_id"
    assert info.value.code == "invalid_input"
    assert why in info.value.message
    assert info.value.message.startswith("request.channel_id")


def test_a_refusal_is_a_value_error():
    with pytest.raises(ValueError):
        check_id("", "id")


def test_new_ids_are_prefixed_opaque_and_distinct():
    ids = {new_id("evt") for _ in range(500)}
    assert len(ids) == 500
    for one in ids:
        prefix, _, tail = one.partition("_")
        assert prefix == "evt" and len(tail) == 16 and int(tail, 16) >= 0
    assert new_id("work_item").startswith("work_item_")


@pytest.mark.parametrize("prefix", ["", "Evt", "evt_", "_evt", "evt-1", "1evt", "evt/x", "evt__x"])
def test_a_bad_prefix_is_refused(prefix):
    with pytest.raises(ValueError):
        new_id(prefix)

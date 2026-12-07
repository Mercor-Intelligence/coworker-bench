"""An @mention wakes exactly the person it names."""

from __future__ import annotations

import pytest

pytest.importorskip("fastmcp")  # importing the coordinator package pulls in the world runtime

from coworker_bench.environment.coordinator.deliveries import (
    DeliveriesConfig,
    resolve_mentions,
)

CONFIG = DeliveriesConfig.model_validate(
    {
        "spaces": [
            {"id": "team", "app": "chat", "kind": "channel", "members": ["target_agent", "ana", "anamaria", "oneil"]}
        ],
        "names": {
            "target_agent": "Isaac Jobinson",
            "ana": "Ana Smith",
            "anamaria": "Ana-Maria Lopez",
            "oneil": "O'Neil Park",
        },
        "emails": {"ana": "ana@corp.test", "anamaria": "am.lopez@corp.test", "oneil": "oneil@corp.test"},
    }
)


def _mentioned(message: str) -> list[str] | None:
    return resolve_mentions(CONFIG, "chat_server_post_message", {"request": {"channel_id": "team", "message": message}})


def test_a_hyphenated_name_does_not_wake_its_prefix_namesake():
    assert _mentioned("@Ana-Maria can you send the deck?") == ["anamaria"]


@pytest.mark.parametrize(
    "message",
    [
        "@Ana can you send the deck?",
        "thanks @Ana.",
        "@Ana - can you look?",
        "@Ana, @Isaac needs it",
        "(@ana)",
        "@Ana's deck is late",
    ],
)
def test_a_plain_mention_still_wakes_its_person(message):
    assert "ana" in _mentioned(message)
    assert "anamaria" not in _mentioned(message)


def test_a_name_with_an_apostrophe_is_matched_whole():
    assert _mentioned("@O'Neil the numbers are in") == ["oneil"]

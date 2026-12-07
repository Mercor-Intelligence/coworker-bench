"""The papers beside the laptop hold only what the agent can read, reworded for a person: the brief drops the
sentences about being an AI agent, and the people are the handbook's and the inbox's.
"""

from __future__ import annotations

import json
from pathlib import Path

from coworker_bench.desktop.brief import PERSON_EDITS, for_person
from coworker_bench.desktop.papers import colleagues_of, people_of, senders_to

MBOX = (
    "From dana@client.example Mon Mar  8 10:10:00 2027\n"
    "From: Dana Whitlow <dana@client.example>\nTo: robin@print.example\nSubject: Proof\n\nHello\n"
    "From owen@print.example Mon Mar  8 10:20:00 2027\n"
    "From: Owen <owen@print.example>\nTo: someone.else@print.example\nSubject: Not for Robin\n\nHi\n"
)


def test_the_brief_is_written_to_a_person():
    manifest = json.loads(Path("examples/first-task/task.manifest.json").read_text(encoding="utf-8"))
    instructions = manifest["targetAgent"]["agentInstructions"]
    for _, agent_reads, _ in PERSON_EDITS:
        assert agent_reads in instructions  # an edit whose phrase is gone would silently stop applying
    text = " ".join(section["body"] for section in for_person(instructions))
    assert "AI agent" not in text and "sign_off" not in text
    assert "End my day" in text


def test_only_mail_sent_to_the_seat_names_a_sender():
    assert senders_to(MBOX, "{}", "robin@print.example") == ["Dana Whitlow"]


def test_people_are_the_handbooks_then_the_inboxs():
    handbook = "You report to Owen Castellanos, plant manager.\n- Priya Nandakumar: press room lead."
    people = people_of(handbook, ["Dana Whitlow", "Priya Nandakumar"], "Robin Ashby")
    assert [(p["name"], p["manager"], p["from"]) for p in people] == [
        ("Owen Castellanos", True, "handbook"),
        ("Priya Nandakumar", False, "handbook"),
        ("Dana Whitlow", False, "inbox"),
    ]


def test_the_address_book_is_the_company_without_the_seat():
    directory = json.dumps({"addresses": ["robin@print.example", "priya.n@print.example", "dana@client.example"]})
    assert colleagues_of(directory, "robin@print.example") == [{"name": "Priya N", "address": "priya.n@print.example"}]

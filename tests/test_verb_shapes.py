"""The verb shapes a coworker's own scripted moves need: thread posts, several recipients, cc, explicit mail
replies and the workplace directory.
"""

import pytest as _pytest

from coworker_bench.environment.coordinator.deliveries import (
    DeliveriesConfig,
    DeliverySpace,
    VerbError,
    compile_verb,
)

CFG = DeliveriesConfig(
    spaces=[
        DeliverySpace(
            id="mb_target_agent",
            app="mail",
            kind="mailbox",
            members=["target_agent"],
            address="analyst@probeworks.example",
        ),
        DeliverySpace(
            id="mb_mira_vca", app="mail", kind="mailbox", members=["mira_vca"], address="mira.okafor@probeworks.example"
        ),
        DeliverySpace(id="mb_uma_vca", app="mail", kind="mailbox", members=["uma_vca"]),  # emails fallback
        DeliverySpace(
            id="mb_desk",
            app="mail",
            kind="mailbox",  # shared inbox / dist-list
            members=["mira_vca", "chen_vca"],
            address="desk@probeworks.example",
        ),
        DeliverySpace(
            id="probe_team",
            app="chat",
            kind="channel",
            members=["target_agent", "mira_vca", "chen_vca", "uma_vca"],
            watchers=["uma_vca"],
        ),
        DeliverySpace(id="dm_mira", app="chat", kind="dm", members=["target_agent", "mira_vca"]),
    ],
    emails={
        "target_agent": "analyst@probeworks.example",
        "mira_vca": "mira.okafor@probeworks.example",
        "chen_vca": "chen.zhao@probeworks.example",
        "uma_vca": "uma.reyes@probeworks.example",
    },
    names={"target_agent": "the analyst", "mira_vca": "Mira Okafor", "chen_vca": "Chen Zhao", "uma_vca": "Uma Reyes"},
)


def test_verb_post_with_a_thread_replies_in_that_thread():
    out = compile_verb(CFG, "uma_vca", [], "post", {"space": "probe_team", "words": "hi", "thread": "t-7"})
    assert out == {
        "tool": "chat_server_reply_to_thread",
        "arguments": {"request": {"channel_id": "probe_team", "post_id": "t-7", "message": "hi"}},
    }


def test_verb_post_with_a_new_thread_starts_it_under_that_id():
    out = compile_verb(CFG, "uma_vca", [], "post", {"space": "probe_team", "words": "hi", "new_thread": "pt-0900"})
    assert out == {
        "tool": "chat_server_post_message",
        "arguments": {"request": {"channel_id": "probe_team", "message": "hi", "topic_id": "pt-0900"}},
    }


def test_verb_post_refuses_both_a_thread_and_a_new_thread():
    with _pytest.raises(VerbError):
        compile_verb(
            CFG, "uma_vca", [], "post", {"space": "probe_team", "words": "hi", "thread": "t-7", "new_thread": "pt-0900"}
        )


def test_verb_write_takes_several_recipients_and_cc():
    out = compile_verb(
        CFG,
        "mira_vca",
        [],
        "write",
        {"person": ["Uma Reyes", "target_agent"], "cc": "Uma Reyes", "subject": "s", "words": "w"},
    )
    mail = out["arguments"]["input"]
    assert mail["to_email"] == ["uma.reyes@probeworks.example", "analyst@probeworks.example"]
    assert mail["cc"] == ["uma.reyes@probeworks.example"]


def test_verb_write_in_reply_to_names_the_answered_mail():
    out = compile_verb(
        CFG, "mira_vca", [], "write", {"person": "Uma Reyes", "subject": "Re: s", "words": "w", "in_reply_to": "m-1@x"}
    )
    assert out["arguments"]["input"]["in_reply_to"] == "<m-1@x>"


def test_verb_write_reaches_the_workplace_directory_only():
    cfg = CFG.model_copy(update={"directory": {"desk@carrier.example": "Carrier Desk"}})
    out = compile_verb(cfg, "mira_vca", [], "write", {"person": "Carrier Desk", "subject": "s", "words": "w"})
    assert out["arguments"]["input"]["to_email"] == "desk@carrier.example"
    with _pytest.raises(VerbError, match="unknown person"):
        compile_verb(cfg, "mira_vca", [], "write", {"person": "other@carrier.example", "words": "w"})


def test_verb_write_forward_refuses_cc_and_in_reply_to():
    items = [{"app": "mail", "reply_to_mail_id": "<m-9@x>", "from": "uma_vca", "attachments": ["deck.pdf"]}]
    for extra in ({"cc": "Uma Reyes"}, {"in_reply_to": "m-1@x"}):
        with _pytest.raises(VerbError, match="forward"):
            compile_verb(
                CFG, "mira_vca", items, "write", {"person": "Uma Reyes", "words": "w", "attach": "deck.pdf"} | extra
            )

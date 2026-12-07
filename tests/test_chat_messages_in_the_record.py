"""The grader keeps every chat post that was sent, and says which thread a reply went in."""

import json

from coworker_bench.grader.run import Run
from coworker_bench.task.run_bundle import CALLS_PATH

T = "2027-01-05T09:30:00+00:00"


def _call(seq, tool, request, result=None):
    rec = {
        "sequence": seq,
        "actor_id": "target_agent",
        "tool_name": tool,
        "sim_time": T,
        "arguments": {"request": request},
        "error": None,
    }
    if result is not None:
        rec["result_summary"] = {"content_items": 1, "text": json.dumps(result)}
    return json.dumps(rec)


def _post(message_id, topic, text, deleted=False):
    post = {
        "creator": {"name": "Robin", "email": "robin@x.com"},
        "created_date": "d",
        "text": "" if deleted else text,
        "topic_id": topic,
        "message_id": message_id,
        "reactions": [],
        "annotations": [],
    }
    return post | ({"message_state": "DELETED"} if deleted else {})


def _run():
    calls = [
        _call(
            1,
            "chat_server_post_message",
            {"channel_id": "ops", "message": "Wrong numbers"},
            {"message_id": "ops/t1/t1", "group_id": "ops", "topic_id": "t1"},
        ),
        _call(
            2,
            "chat_server_post_message",
            {"channel_id": "ops", "message": "Right numbers"},
            {"message_id": "ops/t2/t2", "group_id": "ops", "topic_id": "t2"},
        ),
        _call(
            3,
            "chat_server_delete_post",
            {"channel_id": "ops", "post_id": "ops/t1/t1"},
            {"post_id": "ops/t1/t1", "deleted_replies": 0, "deleted_reactions": 0},
        ),
        _call(
            4,
            "chat_server_reply_to_thread",
            {"channel_id": "ops", "topic_id": "t2", "message": "Checked"},
            {"message_id": "ops/t2/r9", "group_id": "ops", "topic_id": "t2"},
        ),
        _call(
            5,
            "chat_server_reply_to_thread",
            {"channel_id": "ops", "post_id": "ops/t2/t2", "message": "Again"},
            {"message_id": "ops/t2/r10", "group_id": "ops", "topic_id": "t2"},
        ),
    ]
    store = {
        "messages": [
            _post("ops/t1/t1", "t1", "Wrong numbers", deleted=True),
            _post("ops/t2/t2", "t2", "Right numbers"),
            _post("ops/t2/r9", "t2", "Checked"),
            _post("ops/t2/r10", "t2", "Again"),
        ]
    }
    return Run(
        {
            CALLS_PATH: "\n".join(calls).encode(),
            "./.apps_data/chat/Groups/ops/messages.json": json.dumps(store).encode(),
        }
    )


def test_a_post_deleted_later_stays_in_the_record_marked_deleted():
    sent = {m.body: m for m in _run().messages()}
    assert set(sent) == {"Wrong numbers", "Right numbers", "Checked", "Again"}
    assert sent["Wrong numbers"].deleted and sent["Wrong numbers"].post_id == "ops/t1/t1"
    assert not sent["Right numbers"].deleted


def test_a_reply_by_topic_id_names_the_post_that_started_the_thread():
    sent = {m.body: m for m in _run().messages()}
    assert sent["Checked"].in_reply_to == "ops/t2/t2"
    assert sent["Again"].in_reply_to == "ops/t2/t2"
    assert sent["Right numbers"].in_reply_to is None

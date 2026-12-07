"""`onAgentAction:"""

from coworker_bench.compiler.coordinator import coord_trigger
from coworker_bench.grader.health import fires
from coworker_bench.task.model import Trigger


def _call(seq, tool, args):
    return {"sequence": seq, "actor_id": "target_agent", "tool_name": tool, "arguments": args, "error": None}


def _lanes(does, count):
    t = Trigger.model_validate({"onAgentAction": {"does": does, "count": count}})
    return coord_trigger(t, None).model_dump(exclude_unset=True)


def test_second_mail_counts_a_send_and_a_reply():
    calls = [
        _call(
            1, "mail_server_send_mail", {"input": {"to_email": "a@corp.test"}, "resolved_recipients": ["a@corp.test"]}
        ),
        _call(
            2,
            "mail_server_reply_mail",
            {"input": {"original_mail_id": "<m@corp.test>"}, "resolved_recipients": ["b@corp.test"]},
        ),
    ]
    assert fires(_lanes("mail", 2), calls)


def test_second_post_counts_a_post_and_a_thread_reply():
    calls = [
        _call(1, "chat_server_post_message", {"request": {"channel_id": "team"}}),
        _call(2, "chat_server_reply_to_thread", {"request": {"channel_id": "team"}}),
    ]
    assert fires(_lanes("post", 2), calls)

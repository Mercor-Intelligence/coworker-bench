"""A coworker's fixed mail is sent as the task wrote it, in a live run and in the gold run alike."""

import json
import shutil
from pathlib import Path

import pytest

from coworker_bench.compiler import compile_task
from coworker_bench.compiler.coordinator import _say_verb

ARGS = {
    "input": {
        "to_email": "robin.ashby@larkspur.example",
        "subject": "Proof",
        "body": "<p>The proof is <b>approved</b>.</p>",
        "body_format": "html",
    }
}


def _event(tmp_path, args=ARGS):
    task = tmp_path / "first-task"
    shutil.copytree(
        Path(__file__).resolve().parents[1] / "examples/first-task", task, ignore=shutil.ignore_patterns("build")
    )
    m = json.loads((task / "task.manifest.json").read_text())
    dana = next(a for a in m["actors"] if a["id"] == "dana_vca")
    dana["vca"]["moves"] = [
        {
            "id": "mv-dana-approval",
            "trigger": {"at": "2027-03-09T11:00:00-05:00"},
            "say": {"action": {"tool": "mail_server_send_mail", "args": args}},
        }
    ]
    (task / "task.manifest.json").write_text(json.dumps(m, indent=2))
    compile_task(task, validate_gold=False)
    cfg = json.loads((task / "build/coordinator_state/config/config.json").read_text())
    return next(e for e in cfg["events"] if e["event_id"] == "mv-dana-approval")["actions"][0]


def test_an_html_mail_is_sent_as_the_direct_call_with_its_body_format(tmp_path):
    action = _event(tmp_path)
    assert action["type"] == "call_mcp_tool"
    assert action["arguments"]["input"]["body_format"] == "html"


def _mail(**fields):
    from types import SimpleNamespace

    action = SimpleNamespace(
        tool="mail_server_send_mail",
        replyTo=None,
        args={"input": {"to_email": "ana@corp.test", "body": "hi", **fields}},
    )
    return SimpleNamespace(action=action, id="mv-1")


@pytest.mark.parametrize(
    "fields",
    [
        {"body_format": "html"},
        {"references": ["<a@corp.test>"]},
        {"in_reply_to": "<a@corp.test>", "thread_id": "t-1"},
        {"thread_id": "t-1"},
        {"bcc": ["x@corp.test"]},
        {"attachments": ["/filesystem/a.pdf"]},
    ],
)
def test_a_mail_field_the_verb_cannot_carry_sends_the_direct_call(fields):
    assert _say_verb(_mail(**fields), None) is None


def test_a_plain_mail_still_goes_through_the_verb():
    name, args = _say_verb(
        _mail(subject="S", cc=["b@corp.test"], in_reply_to="<a@corp.test>", body_format="plain"), None
    )
    assert name == "write"
    assert args == {
        "person": "ana@corp.test",
        "words": "hi",
        "subject": "S",
        "in_reply_to": "<a@corp.test>",
        "cc": ["b@corp.test"],
    }
    assert _say_verb(_mail(from_email="me@corp.test"), None)[0] == "write"


def test_a_direct_mail_without_from_email_is_sent_from_the_coworkers_own_address(tmp_path):
    action = _event(tmp_path)
    assert "from_email" not in ARGS["input"]
    assert action["arguments"]["input"]["from_email"] == "dana.whitlow@copperleaf.example"


def test_a_from_email_the_task_wrote_is_kept(tmp_path):
    ARGS_WITH = {"input": {**ARGS["input"], "from_email": "someone@elsewhere.example"}}
    action = _event(tmp_path, ARGS_WITH)
    assert action["arguments"]["input"]["from_email"] == "someone@elsewhere.example"


GOLF_TASK = Path(__file__).resolve().parents[1] / "tasks/golf-superintendent-fertilizer-program"
ANSWERED = "<thibodeaux-fall-order-potash-20261007@ossabawgc.example>"
THREAD = "<thibodeaux-fall-order-20261007@ossabawgc.example>"


def _reply(**threading):
    return _mail(subject="Re: Fall order - Harbor", in_reply_to=ANSWERED, **threading)


def test_a_reply_that_repeats_the_answered_mails_thread_goes_through_the_verb():
    name, args = _say_verb(_reply(thread_id=THREAD, references=[THREAD, ANSWERED]), GOLF_TASK)
    assert name == "write"
    assert args["in_reply_to"] == ANSWERED
    assert "thread_id" not in args and "references" not in args


def test_a_reply_that_names_another_thread_sends_the_direct_call():
    assert _say_verb(_reply(thread_id="<elsewhere@ossabawgc.example>"), GOLF_TASK) is None


def test_a_reply_with_another_references_chain_sends_the_direct_call():
    assert _say_verb(_reply(thread_id=THREAD, references=[ANSWERED]), GOLF_TASK) is None


def test_the_superintendents_late_question_compiles_to_his_own_turn(tmp_path):
    task = tmp_path / GOLF_TASK.name
    shutil.copytree(GOLF_TASK, task, ignore=shutil.ignore_patterns("build"))
    compile_task(task, validate_gold=False)
    cfg = json.loads((task / "build/coordinator_state/config/config.json").read_text())
    action = next(e for e in cfg["events"] if e["event_id"] == "evt_marcus_late_question")["actions"][0]
    assert action["type"] == "invoke_agent"
    assert action["actor_id"] == "marcus_vca"
    assert f'"in_reply_to": "{ANSWERED}"' in action["directive"]

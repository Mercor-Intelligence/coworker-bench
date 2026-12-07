"""Mailing a distribution list counts as mailing each member for `onAgentAction: {does: mail, to: X}`."""

import json

from coworker_bench.compiler.coordinator import coord_trigger
from coworker_bench.compiler.mail_directory import distribution_lists
from coworker_bench.grader.health import fires, triggers_cut_off
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Trigger
from coworker_bench.task.run_bundle import CALLS_PATH

EVENT = "ev_priya_ask"

PRIYA = "priya@corp.test"
TEAM = "team@corp.test"
LISTS = {TEAM: ["dana@corp.test", PRIYA]}
MANIFEST = {
    "environment": {
        "apps": [
            {
                "type": "mail",
                "spaces": [
                    {"id": "mb_priya", "kind": "mailbox", "address": PRIYA, "owner": "priya", "members": ["priya"]},
                    {
                        "id": "mb_dana",
                        "kind": "mailbox",
                        "address": "dana@corp.test",
                        "owner": "dana",
                        "members": ["dana"],
                    },
                    {"id": "mb_team", "kind": "mailbox", "address": TEAM, "members": ["priya", "dana"]},
                ],
            }
        ],
        "events": [{"id": EVENT, "trigger": {"onAgentAction": {"does": "mail", "to": PRIYA}}}],
    }
}


def _lanes(lists, **aa):
    trigger = Trigger.model_validate({"onAgentAction": {"does": "mail", **aa}})
    return coord_trigger(trigger, None, lists).model_dump(exclude_unset=True)


def _call(seq, tool, recipients):
    return {
        "sequence": seq,
        "actor_id": "target_agent",
        "tool_name": tool,
        "error": None,
        "arguments": {"input": {}, "resolved_recipients": recipients},
    }


TO_TEAM = _call(1, "mail_server_send_mail", [TEAM])
TO_PRIYA = _call(2, "mail_server_reply_mail", [PRIYA])
TO_OTHERS = _call(3, "mail_server_send_mail", ["ops@corp.test"])


def test_the_manifest_dict_gives_the_same_lists_as_the_compiler():
    assert distribution_lists(MANIFEST) == LISTS


def test_mailing_a_list_priya_is_on_counts_as_mailing_priya():
    assert fires(_lanes(LISTS, to=PRIYA), [TO_TEAM])


def test_mailing_someone_else_does_not():
    assert not fires(_lanes(LISTS, to=PRIYA), [TO_OTHERS])


def test_a_list_mail_and_a_direct_mail_are_her_second_mail():
    assert fires(_lanes(LISTS, to=PRIYA, count=2), [TO_TEAM, TO_PRIYA])
    assert not fires(_lanes(LISTS, to=PRIYA, count=2), [TO_TEAM, TO_OTHERS])


def test_a_person_on_no_list_compiles_as_before():
    assert _lanes(LISTS, to="ops@corp.test") == _lanes(None, to="ops@corp.test")


def _signed_off_after(call: dict) -> Run:
    rows = [
        {
            "sequence": 1,
            "actor_id": "target_agent",
            "result_summary": {"text": "Mail sent successfully. Mail ID: <m1@corp.test>"},
            "sim_time": "2026-07-15T09:30:00+00:00",
            **call,
        },
        {
            "sequence": 2,
            "actor_id": "target_agent",
            "tool_name": "sign_off",
            "arguments": {},
            "result_summary": {"text": '{"status": "signed_off"}'},
            "sim_time": "2026-07-15T10:00:00+00:00",
        },
    ]
    return Run({CALLS_PATH: "\n".join(json.dumps(r) for r in rows).encode()})


def test_run_health_does_not_call_the_event_agent_ended():
    team = {
        "tool_name": "mail_server_send_mail",
        "arguments": {"input": {"to_email": TEAM}, "resolved_recipients": [TEAM]},
    }
    other = {
        "tool_name": "mail_server_send_mail",
        "arguments": {"input": {"to_email": "ops@corp.test"}, "resolved_recipients": ["ops@corp.test"]},
    }
    assert EVENT not in triggers_cut_off(MANIFEST, _signed_off_after(team))
    assert EVENT in triggers_cut_off(MANIFEST, _signed_off_after(other))

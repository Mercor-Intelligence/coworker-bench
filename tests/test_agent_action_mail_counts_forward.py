"""`onAgentAction:"""

from coworker_bench.compiler.coordinator import coord_trigger
from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import MAIL_WRITE_TOOLS
from coworker_bench.grader.health import fires
from coworker_bench.task.model import Trigger

PRIYA = "priya@corp.test"


def _lanes(**aa):
    return coord_trigger(Trigger.model_validate({"onAgentAction": {"does": "mail", **aa}}), None).model_dump(
        exclude_unset=True
    )


def _call(seq, tool, recipients):
    return {
        "sequence": seq,
        "actor_id": "target_agent",
        "tool_name": tool,
        "error": None,
        "arguments": {
            "input": {"original_mail_id": "<m@corp.test>", "to_email": recipients[0]},
            "resolved_recipients": recipients,
        },
    }


def test_a_forward_to_priya_fires():
    assert fires(_lanes(to=PRIYA), [_call(1, "mail_server_forward_mail", [PRIYA])])


def test_a_forward_to_someone_else_does_not_fire():
    assert not fires(_lanes(to=PRIYA), [_call(1, "mail_server_forward_mail", ["dana@corp.test"])])


def test_a_forward_counts_as_the_agents_next_mail():
    calls = [_call(1, "mail_server_send_mail", ["dana@corp.test"]), _call(2, "mail_server_forward_mail", [PRIYA])]
    assert fires(_lanes(), calls[1:])
    assert fires(_lanes(count=2), calls)


def test_a_mail_trigger_watches_every_mail_write_tool():
    watched = [t["selector"]["tool_name"] for t in _lanes()["triggers"]]
    assert watched == list(MAIL_WRITE_TOOLS)

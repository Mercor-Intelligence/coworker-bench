"""The conversation repair and the content-rejection classifier. Agent-runtime tests: this file skips where the
agent extra is not installed (langfuse is its marker), like every test under the agent.
"""

import json

import pytest

pytest.importorskip("langfuse")
from typing import Any

from litellm.exceptions import BadRequestError

from coworker_bench.agent.utils.conversation import (
    INVALID_ARGUMENTS_KEY,
    UNANSWERED_RESULT,
    repair_messages,
)
from coworker_bench.agent.utils.error import (
    is_model_error,
    is_provider_outage,
    is_request_rejected_for_content,
)
from coworker_bench.agent.utils.llm import _should_skip_retry


def _call(call_id, arguments, name="code_exec"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def test_a_truncated_tool_call_becomes_a_json_object_carrying_the_raw_text():
    messages = [
        {"role": "assistant", "content": None, "tool_calls": [_call("c1", '{"input": ')]},
        {
            "role": "tool",
            "tool_call_id": "c1",
            "name": "code_exec",
            "content": "Error: input: Missing required argument",
        },
    ]
    out = repair_messages(messages)
    args = json.loads(out[0]["tool_calls"][0]["function"]["arguments"])
    assert args == {INVALID_ARGUMENTS_KEY: '{"input": '} and len(out) == 2


def test_an_empty_arguments_string_is_a_call_with_no_arguments():
    messages = [
        {"role": "assistant", "content": None, "tool_calls": [_call("c1", ""), _call("c2", None)]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "tool", "tool_call_id": "c2", "content": "ok"},
    ]
    out = repair_messages(messages)
    assert [c["function"]["arguments"] for c in out[0]["tool_calls"]] == ["{}", "{}"]


def test_valid_arguments_and_answered_calls_are_left_alone():
    raw = '{"input": {"code": "ls"}}'
    messages = [
        {"role": "assistant", "content": None, "tool_calls": [_call("c1", raw)]},
        {"role": "tool", "tool_call_id": "c1", "name": "code_exec", "content": "ok"},
    ]
    out = repair_messages(messages)
    assert out[0]["tool_calls"][0]["function"]["arguments"] == raw and out == messages


def test_a_tool_call_without_a_result_gets_one_before_the_next_turn():
    messages = [
        {"role": "assistant", "content": None, "tool_calls": [_call("c1", "{}"), _call("c2", "{}")]},
        {"role": "tool", "tool_call_id": "c1", "name": "code_exec", "content": "ok"},
        {"role": "user", "content": "Continue."},
    ]
    out = repair_messages(messages)
    assert [m["role"] for m in out] == ["assistant", "tool", "tool", "user"]
    assert out[2]["tool_call_id"] == "c2" and out[2]["content"] == UNANSWERED_RESULT


def test_the_history_keeps_what_the_model_wrote_and_only_the_request_is_repaired():
    raw = '{"request": ' + "x" * 5000
    history = [
        {"role": "assistant", "content": None, "tool_calls": [_call("c1", raw)]},
        {"role": "tool", "tool_call_id": "c1", "name": "code_exec", "content": "err"},
    ]
    out = repair_messages(history)
    assert history[0]["tool_calls"][0]["function"]["arguments"] == raw
    assert json.loads(out[0]["tool_calls"][0]["function"]["arguments"]) == {INVALID_ARGUMENTS_KEY: raw[:4000]}
    assert out[1] is history[1]


def test_a_pydantic_message_is_copied_not_changed():
    from coworker_bench.agent.models import LitellmOutputMessage

    message = LitellmOutputMessage.model_validate(
        {"role": "assistant", "content": None, "tool_calls": [_call("c1", '{"request": ')]}
    )
    out = repair_messages([message, {"role": "tool", "tool_call_id": "c1", "content": "err"}])
    assert message.tool_calls[0].function.arguments == '{"request": '
    assert json.loads(out[0].tool_calls[0].function.arguments) == {INVALID_ARGUMENTS_KEY: '{"request": '}


@pytest.mark.parametrize("raw", ['{"value": NaN}', '{"value": Infinity}', '{"value": -Infinity}'])
def test_non_json_numbers_are_repaired_like_any_other_invalid_arguments(raw):
    out = repair_messages([{"role": "assistant", "content": None, "tool_calls": [_call("c1", raw)]}])
    assert json.loads(out[0]["tool_calls"][0]["function"]["arguments"]) == {INVALID_ARGUMENTS_KEY: raw}


def test_an_arguments_object_is_sent_as_its_json_string():
    out = repair_messages(
        [{"role": "assistant", "content": None, "tool_calls": [_call("c1", {"request": {"code": "ls"}})]}]
    )
    assert out[0]["tool_calls"][0]["function"]["arguments"] == '{"request": {"code": "ls"}}'


def test_quoted_nan_is_ordinary_json():
    raw = '{"value": "NaN"}'
    out = repair_messages([{"role": "assistant", "content": None, "tool_calls": [_call("c1", raw)]}])
    assert out[0]["tool_calls"][0]["function"]["arguments"] == raw


def test_the_turn_after_a_truncated_tool_call_is_sent_with_valid_json(monkeypatch):
    """Two requests: the model truncates a tool call, the loop records it and its error result, and the next
    request carries a valid JSON object for that call while the history still holds the truncated string.
    """
    import asyncio

    from litellm import ModelResponse

    from coworker_bench.agent.utils import llm as llm_module

    sent: list[list[Any]] = []

    async def fake_acompletion(**kwargs):
        sent.append(kwargs["messages"])
        return ModelResponse.model_validate(
            {
                "id": "r",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "done"}}],
            }
        )

    monkeypatch.setattr(llm_module, "acompletion", fake_acompletion)
    history = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": None, "tool_calls": [_call("c1", '{"input": ')]},
        {
            "role": "tool",
            "tool_call_id": "c1",
            "name": "code_exec",
            "content": "Error (invalid_input): input: Missing required argument",
        },
    ]
    asyncio.run(llm_module.generate_response("openai/test", history, [], 30, {}))
    assert json.loads(sent[0][2]["tool_calls"][0]["function"]["arguments"]) == {INVALID_ARGUMENTS_KEY: '{"input": '}
    assert history[2]["tool_calls"][0]["function"]["arguments"] == '{"input": '


def _bad_request(text):
    return BadRequestError(message=text, model="fireworks_ai/minimax", llm_provider="fireworks_ai")


def test_a_400_that_names_a_tool_call_is_the_models_rejection_not_an_outage():
    e = _bad_request(
        "Invalid tool call in messages: tool_calls[].function.arguments for function 'code_exec' "
        "must be a JSON object string (or an object), got invalid JSON"
    )
    assert is_request_rejected_for_content(e) and is_model_error(e) and not is_provider_outage(e)


@pytest.mark.parametrize(
    "text",
    [
        "Unsupported parameter: 'include_reasoning'",
        'Invalid JSON payload received. Unknown name "reasoning_effort": Cannot find field.',
        "Invalid value for 'messages[0].role': expected one of 'system', 'user', 'assistant'",
        "Invalid value for 'messages[2].tool_calls[0].function.arguments': expected a string",
        "Invalid value for 'messages[2].tool_calls[0].id': expected a string",
    ],
)
def test_a_400_about_the_request_itself_is_not_a_content_rejection(text):
    assert not is_request_rejected_for_content(_bad_request(text))


@pytest.mark.parametrize(
    "text",
    [
        'Invalid JSON payload received. Unknown name "reasoning_effort": Cannot find field.',
        "Invalid value for 'messages[0].role': expected one of 'system', 'user', 'assistant'",
    ],
)
def test_a_schema_400_is_a_config_error_that_is_not_retried(text):
    assert _should_skip_retry(_bad_request(text)) and not is_model_error(_bad_request(text))

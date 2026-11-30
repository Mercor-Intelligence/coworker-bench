from app_kit.tool import Refusal, kit_tool
from models.chat import ChatMessage, MessagesContainer
from models.requests import ReplyToThreadRequest
from models.responses import MessagePostResponse
from utils.identity import may_write_in, resolve_sender
from utils.post_target import resolve_post
from utils.storage import (
    generate_message_id,
    generate_topic_id,
    get_formatted_date,
    group_dir,
    load_json,
    save_json,
)


@kit_tool(data=MessagePostResponse)
def reply_to_thread(request: ReplyToThreadRequest) -> MessagePostResponse:
    """Reply in a thread. Pass channel_id, message, and either post_id or topic_id. In a
    direct message, the reply is posted as a new message instead."""
    # A non-member gets the same "not found" as a missing group.
    if not may_write_in(load_json(group_dir(request.channel_id), "group_info.json")):
        raise Refusal("not_found", f"Group {request.channel_id} not found")
    messages_data = load_json(group_dir(request.channel_id), "messages.json")
    if not messages_data:
        group_info_data = load_json(group_dir(request.channel_id), "group_info.json")
        if not group_info_data:
            raise Refusal("not_found", f"Group {request.channel_id} not found")
        raise Refusal("not_found", f"Messages file not found for group {request.channel_id}")

    messages_container = MessagesContainer.model_validate(messages_data)

    parent_message = resolve_post(messages_container, request.post_id, request.topic_id)

    group_info_data = load_json(group_dir(request.channel_id), "group_info.json")
    current_user = resolve_sender()

    # "kind" comes from src/coworker_bench/compiler/chat_seed.py.
    is_reply = (group_info_data or {}).get("kind") != "dm"
    topic_id = parent_message.topic_id if is_reply else generate_topic_id()
    message_id = generate_message_id(request.channel_id, topic_id, is_reply=is_reply)
    created_date = get_formatted_date()

    reply_message = ChatMessage(
        creator=current_user,
        created_date=created_date,
        text=request.message,
        topic_id=topic_id,
        message_id=message_id,
    )

    messages_container.messages.append(reply_message)

    save_json(
        group_dir(request.channel_id),
        "messages.json",
        messages_container.model_dump(),
    )

    return MessagePostResponse(
        id=message_id,
        group_id=request.channel_id,
        text=request.message,
        created_date=created_date,
        topic_id=topic_id,
        is_reply=is_reply,
    )

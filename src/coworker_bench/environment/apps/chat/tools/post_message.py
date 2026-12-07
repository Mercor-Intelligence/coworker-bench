from app_kit.tool import Refusal, kit_tool
from models.chat import ChatMessage, MessagesContainer
from models.requests import PostMessageRequest
from models.responses import MessagePostResponse
from utils.identity import may_write_in, resolve_sender
from utils.storage import (
    generate_message_id,
    generate_topic_id,
    get_formatted_date,
    group_dir,
    load_json,
    save_json,
)


@kit_tool(data=MessagePostResponse)
def post_message(request: PostMessageRequest) -> MessagePostResponse:
    """Post a new message in a channel. Pass channel_id and message. The message starts a new
    thread. Pass topic_id to choose that thread's id."""
    messages_data = load_json(group_dir(request.channel_id), "messages.json")
    group_info_data = load_json(group_dir(request.channel_id), "group_info.json")

    if not messages_data and not group_info_data:
        raise Refusal("not_found", f"Group {request.channel_id} not found")
    # A non-member gets the same "not found" as a missing group.
    if not may_write_in(group_info_data):
        raise Refusal("not_found", f"Group {request.channel_id} not found")

    current_user = resolve_sender()

    topic_id = request.topic_id or generate_topic_id()
    message_id = generate_message_id(request.channel_id, topic_id, is_reply=False)
    created_date = get_formatted_date()

    messages_data = load_json(group_dir(request.channel_id), "messages.json")
    if not messages_data:
        messages_container = MessagesContainer(messages=[])
    else:
        messages_container = MessagesContainer.model_validate(messages_data)

    # A root's message_id is its topic_id, so a reused topic_id would duplicate that id.
    if any(m.message_id == message_id for m in messages_container.messages):
        raise Refusal("conflict", f"topic_id {topic_id!r} already roots a message in {request.channel_id}")

    new_message = ChatMessage(
        creator=current_user,
        created_date=created_date,
        text=request.message,
        topic_id=topic_id,
        message_id=message_id,
    )

    messages_container.messages.append(new_message)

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
        is_reply=False,
    )

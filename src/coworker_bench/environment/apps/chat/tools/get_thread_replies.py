from app_kit.tool import Refusal, kit_tool
from models.chat import MessagesContainer
from models.requests import GetThreadRepliesRequest
from models.responses import MessageInfo, ThreadRepliesResponse
from utils.identity import caller_email, channel_visible_to
from utils.storage import group_dir, load_json, parse_chat_date


@kit_tool(data=ThreadRepliesResponse)
def get_thread_replies(request: GetThreadRepliesRequest) -> ThreadRepliesResponse:
    """Read a whole thread: the message that started it and every reply, oldest first."""
    # A non-member gets the same "not found" as a missing group.
    if not channel_visible_to(load_json(group_dir(request.channel_id), "group_info.json"), caller_email()):
        raise Refusal("not_found", f"Group {request.channel_id} not found")
    messages_data = load_json(group_dir(request.channel_id), "messages.json")
    if not messages_data:
        group_info_data = load_json(group_dir(request.channel_id), "group_info.json")
        if not group_info_data:
            raise Refusal("not_found", f"Group {request.channel_id} not found")
        raise Refusal("not_found", f"Messages file not found for group {request.channel_id}")

    messages_container = MessagesContainer.model_validate(messages_data)

    stored = messages_container.messages
    root_message = next((msg for msg in stored if msg.message_id == request.post_id), None) or next(
        (msg for msg in stored if msg.topic_id == request.post_id), None
    )
    if not root_message:
        raise Refusal("not_found", f"Message {request.post_id} not found")

    thread_messages = [msg for msg in messages_container.messages if msg.topic_id == root_message.topic_id]

    # Sort by instant: the display string does not sort (1:00 PM before 11:59 AM). Storage order is
    # posting order and stands when any stamp cannot be read.
    stamps = [parse_chat_date(msg.created_date) for msg in thread_messages]
    if all(stamps):
        order = sorted(range(len(thread_messages)), key=lambda i: stamps[i])
        thread_messages = [thread_messages[i] for i in order]

    messages = []
    root_post_info = None

    for msg in thread_messages:
        msg_info = MessageInfo(
            message_id=msg.message_id,
            creator_name=msg.creator.name if msg.creator else "Unknown",
            creator_email=msg.creator.email if msg.creator else "unknown@example.com",
            text=msg.text,
            created_date=msg.created_date or "Unknown",
            topic_id=msg.topic_id,
            reaction_count=len(msg.reactions),
            is_deleted=msg.message_state == "DELETED",
        )

        if msg.message_id == root_message.message_id:
            root_post_info = msg_info
        else:
            messages.append(msg_info)

    return ThreadRepliesResponse(
        posts=messages,
        root_post=root_post_info,
    )

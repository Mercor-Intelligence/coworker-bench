from app_kit.tool import Refusal, kit_tool
from models.chat import MessagesContainer
from models.requests import GetChannelHistoryRequest
from models.responses import GroupHistoryResponse, MessageInfo
from utils.identity import caller_email, channel_visible_to
from utils.storage import group_dir, load_json


@kit_tool(data=GroupHistoryResponse)
def get_channel_history(request: GetChannelHistoryRequest) -> GroupHistoryResponse:
    """Read a channel's messages, newest first. Only messages that start a thread are listed.
    Use get_thread_replies to read the replies. You can read only channels you belong to."""
    # A non-member gets the same "not found" as a missing group.
    group_info_data = load_json(group_dir(request.channel_id), "group_info.json")
    if not channel_visible_to(group_info_data, caller_email()):
        raise Refusal("not_found", f"Group {request.channel_id} not found")
    messages_data = load_json(group_dir(request.channel_id), "messages.json")
    if not messages_data:
        group_info_data = load_json(group_dir(request.channel_id), "group_info.json")
        if not group_info_data:
            raise Refusal("not_found", f"Group {request.channel_id} not found")
        messages_data = {"messages": []}

    messages_container = MessagesContainer.model_validate(messages_data)

    # Replies share their root's topic_id, so a thread's reply count is its size minus the root.
    thread_sizes: dict[str, int] = {}
    for msg in messages_container.messages:
        thread_sizes[msg.topic_id] = thread_sizes.get(msg.topic_id, 0) + 1

    root_messages = [msg for msg in messages_container.messages if msg.topic_id == msg.message_id.split("/")[-1]]
    root_messages.reverse()

    start_idx = request.page * request.limit
    end_idx = start_idx + request.limit
    paginated_messages = root_messages[start_idx:end_idx]

    messages = []
    for msg in paginated_messages:
        messages.append(
            MessageInfo(
                message_id=msg.message_id,
                creator_name=msg.creator.name if msg.creator else "Unknown",
                creator_email=msg.creator.email if msg.creator else "unknown@example.com",
                text=msg.text,
                created_date=msg.created_date or "Unknown",
                topic_id=msg.topic_id,
                reaction_count=len(msg.reactions),
                reply_count=max(thread_sizes.get(msg.topic_id, 1) - 1, 0),
                is_deleted=msg.message_state == "DELETED",
            )
        )

    return GroupHistoryResponse(
        messages=messages,
        has_next=end_idx < len(root_messages),
        has_prev=request.page > 0,
        page=request.page,
        per_page=request.limit,
    )

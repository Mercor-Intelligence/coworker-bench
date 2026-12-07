from app_kit.tool import Refusal, kit_tool
from models.chat import DeletionMetadata, MessagesContainer
from models.requests import DeletePostRequest
from models.responses import DeletePostResponse
from utils.identity import acting_identity, caller_email, may_delete_post, may_write_in
from utils.storage import get_formatted_date, group_dir, load_json, save_json


@kit_tool(data=DeletePostResponse)
def delete_post(request: DeletePostRequest) -> DeletePostResponse:
    """Delete a message you posted. Its text and reactions are removed, and it shows as deleted.
    Replies to it stay. Deleting a message that is already deleted changes nothing."""
    acting_identity()
    # A non-member gets the same "not found" as a missing group.
    if not may_write_in(load_json(group_dir(request.channel_id), "group_info.json")):
        raise Refusal("not_found", f"Group {request.channel_id} not found")
    messages_data = load_json(group_dir(request.channel_id), "messages.json")
    if not messages_data:
        raise Refusal("not_found", f"Messages file not found for group {request.channel_id}")

    messages_container = MessagesContainer.model_validate(messages_data)

    # post_id is a message_id, or a topic_id naming the post that started the thread.
    target_message = next((m for m in messages_container.messages if m.message_id == request.post_id), None) or next(
        (m for m in messages_container.messages if m.topic_id == request.post_id), None
    )

    if not target_message:
        raise Refusal("not_found", f"Message {request.post_id} not found")

    if not may_delete_post(target_message.creator):
        raise Refusal(
            "forbidden",
            f"Message {request.post_id} was posted by someone else; you can only delete your own posts",
        )

    if target_message.message_state == "DELETED":
        return DeletePostResponse(id=target_message.message_id, changed=False)

    target_message.message_state = "DELETED"
    target_message.deleted_date = get_formatted_date()
    target_message.deletion_metadata = DeletionMetadata(deletion_type="CREATOR", deleted_by=caller_email())
    deleted_reactions = len(target_message.reactions)

    target_message.text = ""
    target_message.reactions = []
    target_message.annotations = []

    # Only a thread's root, the first post of its topic, has replies; deleting a reply reports 0.
    thread = [m for m in messages_container.messages if m.topic_id == target_message.topic_id]
    deleted_replies = len(thread) - 1 if thread[0] is target_message else 0

    save_json(
        group_dir(request.channel_id),
        "messages.json",
        messages_container.model_dump(),
    )

    return DeletePostResponse(
        id=target_message.message_id,
        changed=True,
        deleted_replies=deleted_replies,
        deleted_reactions=deleted_reactions,
    )

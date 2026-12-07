"""Resolve which stored post a call addresses."""

from app_kit.tool import Refusal
from models.chat import ChatMessage, MessagesContainer


def resolve_post(container: MessagesContainer, post_id: str | None, topic_id: str | None) -> ChatMessage:
    """The live post a call acts on: by message_id, else the root of the topic `post_id` names, else a topic's newest live post.

    A deleted post is refused.
    """
    if post_id is not None:
        target = next((m for m in container.messages if m.message_id.strip() == post_id), None) or next(
            (m for m in container.messages if m.topic_id.strip() == post_id), None
        )
        if target is None:
            raise Refusal("not_found", f"Message {post_id} not found")
        if target.message_state == "DELETED":
            raise Refusal("not_found", f"Message {post_id} has been deleted")
        return target
    in_topic = [m for m in container.messages if m.topic_id.strip() == topic_id]
    if not in_topic:
        raise Refusal("not_found", f"Topic {topic_id} not found")
    # Posts are appended in the order they are made, so the last is the newest.
    live = [m for m in in_topic if m.message_state != "DELETED"]
    if not live:
        raise Refusal("not_found", f"Every message in topic {topic_id} has been deleted")
    return live[-1]

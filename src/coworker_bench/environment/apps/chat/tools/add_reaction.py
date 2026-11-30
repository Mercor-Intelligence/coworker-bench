from app_kit.tool import Refusal, kit_tool
from models.chat import EmojiReaction, MessageReaction, MessagesContainer
from models.requests import AddReactionRequest
from models.responses import ReactionResponse
from utils.identity import acting_email, may_write_in
from utils.post_target import resolve_post
from utils.storage import get_formatted_date, group_dir, load_json, save_json


@kit_tool(data=ReactionResponse)
def add_reaction(request: AddReactionRequest) -> ReactionResponse:
    """Add an emoji reaction to a message. Pass channel_id, emoji_name, and either post_id or
    topic_id. With topic_id, the reaction goes on the newest message in that thread."""
    reactor = acting_email()
    # A non-member gets the same "not found" as a missing group.
    if not may_write_in(load_json(group_dir(request.channel_id), "group_info.json")):
        raise Refusal("not_found", f"Group {request.channel_id} not found")
    messages_data = load_json(group_dir(request.channel_id), "messages.json")
    if not messages_data:
        raise Refusal("not_found", f"Messages file not found for group {request.channel_id}")

    messages_container = MessagesContainer.model_validate(messages_data)

    target_message = resolve_post(messages_container, request.post_id, request.topic_id)

    existing_reaction = None
    for reaction in target_message.reactions:
        if reaction.emoji.unicode == request.emoji_name:
            existing_reaction = reaction
            break

    if existing_reaction:
        if reactor.lower() in {e.lower() for e in existing_reaction.reactor_emails}:
            # A reaction seeded with the channel has no time, so the post's time stands in.
            added = (
                existing_reaction.reacted_at.get(reactor.lower()) or target_message.created_date or get_formatted_date()
            )
            return ReactionResponse(
                id=target_message.message_id,
                changed=False,
                user_id=reactor,
                emoji_name=request.emoji_name,
                create_at=added,
            )
        existing_reaction.reactor_emails.append(reactor)
    else:
        existing_reaction = MessageReaction(
            emoji=EmojiReaction(unicode=request.emoji_name),
            reactor_emails=[reactor],
        )
        target_message.reactions.append(existing_reaction)
    now = get_formatted_date()
    existing_reaction.reacted_at[reactor.lower()] = now

    save_json(
        group_dir(request.channel_id),
        "messages.json",
        messages_container.model_dump(),
    )

    return ReactionResponse(
        id=target_message.message_id,
        changed=True,
        user_id=reactor,
        emoji_name=request.emoji_name,
        create_at=now,
    )

from app_kit.tool import Refusal, kit_tool
from models.chat import ChatMessage, MessagesContainer
from models.requests import RenameChannelRequest
from models.responses import ChannelRenameResponse
from utils.identity import may_write_in, resolve_sender
from utils.storage import (
    generate_message_id,
    generate_topic_id,
    get_formatted_date,
    group_dir,
    list_directories,
    load_json,
    save_json,
)


def _bare(name: str) -> str:
    return name.removeprefix("#").lower()


@kit_tool(data=ChannelRenameResponse)
def rename_channel(request: RenameChannelRequest) -> ChannelRenameResponse:
    """Rename a channel you belong to. Pass channel_id and new_name. Only the name changes: the
    id, messages and members stay the same. A notice about the rename is posted in the channel.
    A direct message cannot be renamed. Renaming a channel to the name it has changes nothing."""
    folder = group_dir(request.channel_id)
    group_info_data = load_json(folder, "group_info.json")
    if not group_info_data or not may_write_in(group_info_data):
        raise Refusal("not_found", f"Channel {request.channel_id} not found")
    if group_info_data.get("kind") == "dm":
        raise Refusal("conflict", "A direct message cannot be renamed")

    old_name = group_info_data["name"]
    if _bare(old_name) == request.new_name:
        return ChannelRenameResponse(id=request.channel_id, changed=False, old_name=old_name, new_name=old_name)
    # Names are unique across every channel, including ones the caller is not in; the refusal text
    # is the same for any clash so it does not reveal which channel holds the name.
    for other in list_directories("Groups"):
        info = load_json(f"Groups/{other}", "group_info.json")
        if other != request.channel_id and info and _bare(info.get("name", "")) == request.new_name:
            raise Refusal("conflict", f"The name {request.new_name!r} is not available; choose another name")

    # Keep the seeded "#name" spelling.
    new_name = f"#{request.new_name}" if old_name.startswith("#") else request.new_name
    renamed_info = {**group_info_data, "name": new_name}

    creator = resolve_sender()
    topic_id = generate_topic_id()
    message_id = generate_message_id(request.channel_id, topic_id, is_reply=False)
    messages_container = MessagesContainer.model_validate(load_json(folder, "messages.json") or {"messages": []})
    messages_container.messages.append(
        ChatMessage(
            creator=creator,
            created_date=get_formatted_date(),
            text=f'{creator.name} renamed the channel from "{old_name}" to "{new_name}"',
            topic_id=topic_id,
            message_id=message_id,
        )
    )

    # The new name and its notice land together: if the notice cannot be saved, the old name is restored.
    save_json(folder, "group_info.json", renamed_info)
    try:
        save_json(folder, "messages.json", messages_container.model_dump())
    except Exception:
        save_json(folder, "group_info.json", group_info_data)
        raise

    return ChannelRenameResponse(
        id=request.channel_id,
        changed=True,
        old_name=old_name,
        new_name=new_name,
        message_id=message_id,
    )

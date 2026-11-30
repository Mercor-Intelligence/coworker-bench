import os

from app_kit.tool import kit_tool
from loguru import logger
from models.chat import GroupInfo, GroupMember, MessagesContainer
from models.requests import ListChannelsRequest
from models.responses import GroupInfoResponse, GroupsListResponse
from utils.config import CHAT_DATA_ROOT
from utils.identity import caller_email, channel_visible_to
from utils.path import resolve_chat_path
from utils.storage import list_directories, load_json


@kit_tool(data=GroupsListResponse)
def list_channels(request: ListChannelsRequest) -> GroupsListResponse:
    """List the channels and direct messages you belong to, with their members, one page at a
    time."""
    me = caller_email()

    groups_path = resolve_chat_path("Groups")
    logger.debug(f"Looking for groups in: {groups_path}")

    if not os.path.exists(groups_path):
        if os.path.exists(CHAT_DATA_ROOT):
            contents = os.listdir(CHAT_DATA_ROOT)
            logger.warning(
                f"Groups directory does not exist at: {groups_path}. "
                f"CHAT_DATA_ROOT ({CHAT_DATA_ROOT}) contents: {contents}"
            )
        else:
            logger.warning(f"CHAT_DATA_ROOT does not exist: {CHAT_DATA_ROOT}")

    group_dirs = list_directories("Groups")
    logger.debug(f"Found {len(group_dirs)} group directories: {group_dirs}")

    groups_list = []
    for group_dir in group_dirs:
        try:
            group_info_data = load_json(f"Groups/{group_dir}", "group_info.json")

            if not channel_visible_to(group_info_data, me):
                continue

            messages_data = load_json(f"Groups/{group_dir}", "messages.json")
            message_count = 0
            posters: dict[str, GroupMember] = {}

            if messages_data and "messages" in messages_data:
                messages_container = MessagesContainer.model_validate(messages_data)
                message_count = len(messages_container.messages)
                # Bots have no email, so their name identifies them.
                for msg in messages_container.messages:
                    if msg.creator:
                        identifier = msg.creator.email or msg.creator.name
                        if identifier and identifier not in posters:
                            posters[identifier] = GroupMember(
                                name=msg.creator.name,
                                email=msg.creator.email,
                                user_type=msg.creator.user_type,
                            )

            if group_info_data:
                group_info = GroupInfo.model_validate(group_info_data)
                group_name = group_info.name
                members = group_info.members
            else:
                group_name = group_dir
                members = list(posters.values())

            if not group_info_data and message_count == 0:
                logger.debug(f"Skipping group {group_dir}: no group_info and no messages")
                continue

            groups_list.append(
                {
                    "id": group_dir,
                    "name": group_name,
                    "member_count": len(members),
                    "members": members,
                    "message_count": message_count,
                }
            )
        except Exception as e:
            logger.warning(f"Failed to parse group {group_dir}: {e}")
            continue

    start_idx = request.page * request.limit
    end_idx = start_idx + request.limit
    paginated_groups = groups_list[start_idx:end_idx]

    groups = [GroupInfoResponse.model_validate(group) for group in paginated_groups]

    return GroupsListResponse(
        groups=groups,
        total_count=len(groups_list),
        page=request.page,
        per_page=request.limit,
    )

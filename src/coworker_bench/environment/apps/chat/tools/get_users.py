from app_kit.tool import kit_tool
from loguru import logger
from models.chat import UserInfo as ChatUserInfo
from models.requests import GetUsersRequest
from models.responses import UserInfo, UsersListResponse
from utils.identity import seeded_users
from utils.storage import list_directories, load_json


def _directory_entry(user_id: str, name: str, email: str, user_type: str) -> dict:
    name_parts = name.split()
    return {
        "id": user_id,
        "username": email.split("@")[0],
        "email": email,
        "first_name": name_parts[0] if name_parts else "",
        "last_name": " ".join(name_parts[1:]),
        "is_bot": user_type != "Human",
    }


@kit_tool(data=UsersListResponse)
def get_users(request: GetUsersRequest) -> UsersListResponse:
    """List the people in the workplace chat, one page at a time."""
    users_list = []
    for user_dir in list_directories("Users"):
        user_data = load_json(f"Users/{user_dir}", "user_info.json")
        if user_data:
            try:
                user = ChatUserInfo.model_validate(user_data).user
                users_list.append(_directory_entry(user_dir, user.name, user.email, user.user_type))
            except Exception as e:
                logger.warning(f"Failed to parse user {user_dir}: {e}")
                continue

    listed = {user["email"].lower() for user in users_list}
    for actor_id, ident in seeded_users().items():
        if ident["email"].lower() not in listed:
            users_list.append(
                _directory_entry(actor_id, ident.get("name") or "", ident["email"], ident.get("user_type") or "Human")
            )

    start_idx = request.page * request.limit
    end_idx = start_idx + request.limit
    paginated_users = users_list[start_idx:end_idx]

    users = [UserInfo.model_validate(user) for user in paginated_users]

    return UsersListResponse(
        users=users,
        total_count=len(users_list),
        page=request.page,
        per_page=request.limit,
    )

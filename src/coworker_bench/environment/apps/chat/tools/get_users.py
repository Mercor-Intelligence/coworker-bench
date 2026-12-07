from app_kit.tool import kit_tool
from models.chat import UserProfile
from models.requests import GetUsersRequest
from models.responses import UserInfo, UsersListResponse
from utils.identity import directory_users, username_for


def _directory_entry(user: UserProfile) -> UserInfo:
    name_parts = user.name.split()
    return UserInfo(
        name=user.name,
        username=username_for(user.email),
        email=user.email,
        first_name=name_parts[0] if name_parts else "",
        last_name=" ".join(name_parts[1:]),
        is_bot=user.user_type != "Human",
    )


@kit_tool(data=UsersListResponse)
def get_users(request: GetUsersRequest) -> UsersListResponse:
    """List the people in the workplace chat, one page at a time."""
    users_list = directory_users()

    start_idx = request.page * request.limit
    end_idx = start_idx + request.limit
    return UsersListResponse(
        users=[_directory_entry(user) for user in users_list[start_idx:end_idx]],
        total_count=len(users_list),
        page=request.page,
        per_page=request.limit,
    )

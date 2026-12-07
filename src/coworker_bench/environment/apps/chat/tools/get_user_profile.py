from app_kit.tool import Refusal, kit_tool
from models.requests import GetUserProfileRequest
from models.responses import UserProfileResponse
from utils.identity import directory_users, username_for


@kit_tool(data=UserProfileResponse)
def get_user_profile(request: GetUserProfileRequest) -> UserProfileResponse:
    """Look up one person's profile by their username or email address from get_users."""
    account = request.account.strip()
    matches = [
        user
        for user in directory_users()
        if account.lower() == (user.email if "@" in account else username_for(user.email)).lower()
    ]
    if not matches:
        raise Refusal("not_found", f"User {account} not found")
    if len(matches) > 1:
        raise Refusal(
            "conflict", "More than one person has that username. Use the full email address.", field="account"
        )
    user = matches[0]

    name_parts = user.name.split()
    first_name = name_parts[0] if name_parts else ""
    last_name = " ".join(name_parts[1:])

    return UserProfileResponse(
        name=user.name,
        username=username_for(user.email),
        email=user.email,
        first_name=first_name,
        last_name=last_name,
        nickname="",
        position="",
        roles="",
        locale="en",
        timezone={},
        is_bot=user.user_type != "Human",
        bot_description="",
        last_picture_update=0,
        create_at=None,
        update_at=None,
    )

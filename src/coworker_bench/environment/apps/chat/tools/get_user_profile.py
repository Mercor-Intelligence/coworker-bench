from app_kit.tool import Refusal, kit_tool
from models.chat import UserInfo as ChatUserInfo
from models.chat import UserProfile
from models.requests import GetUserProfileRequest
from models.responses import UserProfileResponse
from utils.identity import find_seeded_user
from utils.storage import load_json, user_dir


@kit_tool(data=UserProfileResponse)
def get_user_profile(request: GetUserProfileRequest) -> UserProfileResponse:
    """Look up one person's name and email address by their id from get_users."""
    user_id = request.user_id
    user_data = load_json(user_dir(user_id), "user_info.json")
    if user_data:
        user = ChatUserInfo.model_validate(user_data).user
    else:
        seeded = find_seeded_user(user_id)
        if seeded is None:
            raise Refusal("not_found", f"User {user_id} not found")
        user_id, ident = seeded
        user = UserProfile.model_validate(ident)

    name_parts = user.name.split()
    first_name = name_parts[0] if name_parts else ""
    last_name = " ".join(name_parts[1:])

    return UserProfileResponse(
        id=user_id,
        username=user.email.split("@")[0],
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

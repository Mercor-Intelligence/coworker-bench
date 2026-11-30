from mcp_schema import OutputBaseModel as BaseModel
from models.chat import GroupMember
from pydantic import ConfigDict, Field


class GroupInfoResponse(BaseModel):
    """One channel or direct message."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(
        ...,
        description="The channel's id (for example, 'press_floor'). Pass it as channel_id to the other chat tools.",
    )
    name: str = Field(
        ...,
        description="The channel's name. For a direct message it may be the same as the id.",
    )
    member_count: int = Field(
        default=0,
        description="How many members the channel has.",
    )
    members: list[GroupMember] = Field(
        default_factory=list,
        description="The channel's members, including those who have not posted.",
    )
    message_count: int = Field(
        default=0,
        description="How many messages the channel holds, replies included.",
    )


class GroupsListResponse(BaseModel):
    """Your channels and direct messages, one page."""

    model_config = ConfigDict(extra="forbid")

    groups: list[GroupInfoResponse] = Field(
        ...,
        description="The channels on this page.",
    )
    total_count: int = Field(
        ...,
        description="How many channels you belong to, across all pages.",
    )
    page: int = Field(
        ...,
        description="The page returned, counting from 0.",
    )
    per_page: int = Field(
        ...,
        description="The limit you asked for.",
    )


class MessageInfo(BaseModel):
    """One chat message."""

    model_config = ConfigDict(extra="ignore")

    message_id: str = Field(
        ...,
        description="The message's id, written as '<channel id>/<topic_id>/<unique id>' (for example, 'press_floor/pf0001/pf0001'). Pass it as post_id to reply_to_thread, add_reaction, delete_post or get_thread_replies.",
    )
    creator_name: str = Field(
        ...,
        description="The author's name. 'Unknown' if not recorded.",
    )
    creator_email: str = Field(
        ...,
        description="The author's email address. 'unknown@example.com' if not recorded.",
    )
    text: str = Field(
        ...,
        description="The text of the message. Empty if the message was deleted.",
    )
    created_date: str = Field(
        ...,
        description="When the message was posted, as text such as 'Monday, March 08, 2027 at 09:05:00 PM UTC'. 'Unknown' if not recorded.",
    )
    topic_id: str = Field(
        ...,
        description="The id of the thread the message is in. For the message that starts a thread, it is the last part of its message_id.",
    )
    reaction_count: int = Field(
        default=0,
        description="How many emoji reactions the message has.",
    )
    reply_count: int = Field(
        default=0,
        description="How many replies the thread has. Read them with get_thread_replies. Always 0 in get_thread_replies results.",
    )
    is_deleted: bool = Field(
        default=False,
        description="True if the message was deleted.",
    )


class GroupHistoryResponse(BaseModel):
    """Messages in a channel, one page."""

    model_config = ConfigDict(extra="forbid")

    messages: list[MessageInfo] = Field(
        ...,
        description="Messages that start a thread, newest first. Replies are not included.",
    )
    has_next: bool = Field(
        ...,
        description="True if there is a next page.",
    )
    has_prev: bool = Field(
        ...,
        description="True if there is an earlier page (page is more than 0).",
    )
    page: int = Field(
        ...,
        description="The page returned, counting from 0.",
    )
    per_page: int = Field(
        ...,
        description="The limit you asked for.",
    )


class MessagePostResponse(BaseModel):
    """The message you posted."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        ...,
        description="The new message's message_id, written as '<channel id>/<topic_id>/<unique id>'. Pass it as post_id to the other chat tools.",
    )
    changed: bool = Field(True, description="Always true: the message was posted.")
    group_id: str = Field(
        ...,
        description="The channel it was posted in (your channel_id).",
    )
    topic_id: str = Field(
        ...,
        description="The id of the thread the message is in. A new post starts its own thread.",
    )
    is_reply: bool = Field(
        default=False,
        description="True if the message was posted as a reply in a thread. False for post_message, and for a reply in a direct message, which is posted as a new message.",
    )
    created_date: str = Field(
        ...,
        description="When the message was posted, as text such as 'Monday, March 08, 2027 at 09:05:00 PM UTC'.",
    )
    text: str = Field(
        ...,
        description="The text that was posted.",
    )


class ReactionResponse(BaseModel):
    """The reaction you added."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        ...,
        description="The message_id of the message you reacted to.",
    )
    changed: bool = Field(..., description="False when you had already reacted with this emoji.")
    user_id: str = Field(
        ...,
        description="Your email address.",
    )
    emoji_name: str = Field(
        ...,
        description="The emoji you added.",
    )
    create_at: str = Field(
        ...,
        description="When the reaction was added, as text such as 'Monday, March 08, 2027 at 09:05:00 PM UTC'.",
    )


class DeletePostResponse(BaseModel):
    """The message you deleted."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        ...,
        description="The message_id of the deleted message.",
    )
    changed: bool = Field(..., description="False when the message was already deleted.")
    deleted_replies: int = Field(
        default=0,
        description="How many replies the deleted message's thread has. The replies are not deleted.",
    )
    deleted_reactions: int = Field(
        default=0,
        description="How many reactions were removed with the message.",
    )


class ChannelRenameResponse(BaseModel):
    """The channel you renamed."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        ...,
        description="The channel's id. A rename does not change it.",
    )
    changed: bool = Field(..., description="False when the channel already had that name.")
    old_name: str = Field(..., description="The channel's name before the rename.")
    new_name: str = Field(..., description="The channel's name after the rename.")
    message_id: str | None = Field(
        None,
        description="The message_id of the notice about the rename posted in the channel. Null when nothing changed.",
    )


class ThreadRepliesResponse(BaseModel):
    """A thread: its first message and its replies."""

    model_config = ConfigDict(extra="forbid")

    posts: list[MessageInfo] = Field(
        ...,
        description="The replies, oldest first. The first message of the thread is not included.",
    )
    root_post: MessageInfo | None = Field(
        default=None,
        description="The message that started the thread.",
    )


class UserInfo(BaseModel):
    """One person."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(
        ...,
        description="The person's id. Pass it as user_id to get_user_profile.",
    )
    username: str = Field(
        ...,
        description="The part of the email address before the @ (for example, 'john.smith' for 'john.smith@example.com').",
    )
    email: str = Field(
        default="",
        description="The person's email address.",
    )
    first_name: str = Field(
        default="",
        description="The first word of the person's name.",
    )
    last_name: str = Field(
        default="",
        description="The rest of the person's name after the first word. Empty if the name is one word.",
    )
    nickname: str = Field(
        default="",
        description="Always empty.",
    )
    position: str = Field(
        default="",
        description="Always empty.",
    )
    roles: str = Field(
        default="",
        description="Always empty.",
    )
    is_bot: bool = Field(
        default=False,
        description="True if the account is a bot, not a person.",
    )


class UsersListResponse(BaseModel):
    """People in the workplace chat, one page."""

    model_config = ConfigDict(extra="forbid")

    users: list[UserInfo] = Field(
        ...,
        description="The people on this page.",
    )
    total_count: int = Field(
        ...,
        description="How many people there are, across all pages.",
    )
    page: int = Field(
        ...,
        description="The page returned, counting from 0.",
    )
    per_page: int = Field(
        ...,
        description="The limit you asked for.",
    )


class UserProfileResponse(BaseModel):
    """One person's profile."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        ...,
        description="The person's id (your user_id).",
    )
    username: str = Field(
        ...,
        description="The part of the email address before the @ (for example, 'john.smith').",
    )
    email: str = Field(
        default="",
        description="The person's email address.",
    )
    first_name: str = Field(
        default="",
        description="The first word of the person's name.",
    )
    last_name: str = Field(
        default="",
        description="The rest of the person's name after the first word. Empty if the name is one word.",
    )
    nickname: str = Field(
        default="",
        description="Always empty.",
    )
    position: str = Field(
        default="",
        description="Always empty.",
    )
    roles: str = Field(
        default="",
        description="Always empty.",
    )
    locale: str = Field(
        default="",
        description="Always 'en'.",
    )
    timezone: dict = Field(
        default_factory=dict,
        description="Always an empty object.",
    )
    is_bot: bool = Field(
        default=False,
        description="True if the account is a bot, not a person.",
    )
    bot_description: str = Field(
        default="",
        description="Always empty.",
    )
    last_picture_update: int = Field(
        default=0,
        description="Always 0.",
    )
    create_at: str | None = Field(
        default=None,
        description="Always null.",
    )
    update_at: str | None = Field(
        default=None,
        description="Always null.",
    )

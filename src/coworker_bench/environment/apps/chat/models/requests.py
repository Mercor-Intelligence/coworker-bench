import re
from typing import Annotated

from app_kit.inputs import IdArg, Line, NonBlank, Text
from mcp_schema import FlatBaseModel as BaseModel
from pydantic import ConfigDict, Field, field_validator, model_validator


def _one_post_selector(post_id: str | None, topic_id: str | None) -> tuple[str | None, str | None]:
    """Exactly one of post_id / topic_id."""
    if (post_id is None) == (topic_id is None):
        raise ValueError("Supply exactly one of post_id or topic_id")
    return post_id, topic_id


_TOPIC_ID_SELECTOR = (
    "The topic_id of a thread. The newest message in that thread is the one used. "
    "Give exactly one of post_id or topic_id."
)


class ListChannelsRequest(BaseModel):
    """Which page of your channels to list."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(
        default=100,
        ge=1,
        description="How many channels to return per page. Default: 100. At least 1.",
    )
    page: int = Field(
        default=0,
        ge=0,
        description="Which page to return, counting from 0. Default: 0.",
    )


class GetChannelHistoryRequest(BaseModel):
    """The channel to read, and which page."""

    model_config = ConfigDict(extra="forbid")

    channel_id: IdArg = Field(
        ...,
        description="The id of the channel to read, from list_channels (for example, 'press_floor').",
    )
    limit: int = Field(
        default=30,
        ge=1,
        description="How many messages that start a thread to return per page. Replies are not counted. Default: 30. At least 1.",
    )
    page: int = Field(
        default=0,
        ge=0,
        description="Which page to return, counting from 0. Default: 0.",
    )


class PostMessageRequest(BaseModel):
    """The message to post."""

    model_config = ConfigDict(extra="forbid")

    channel_id: IdArg = Field(
        ...,
        description="The id of the channel to post in, from list_channels (for example, 'press_floor').",
    )
    message: Annotated[Text, NonBlank] = Field(
        ...,
        description="The text of the message.",
    )
    topic_id: str | None = Field(
        default=None,
        description="A topic_id for the thread this message starts, so later calls can name the thread. It must not already start a thread in this channel. Leave it unset to get a random one.",
    )

    @field_validator("topic_id")
    @classmethod
    def _authored_topic_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        # A blank pin would mint a random topic and make a scripted thread nondeterministic.
        if not (stripped := value.strip()):
            raise ValueError("topic_id must not be blank")
        # A message_id is `<channel>/<topic_id>/<id>`; a "/" in the topic_id would make it unparseable.
        if "/" in stripped:
            raise ValueError("topic_id must not contain '/'")
        return stripped


class ReplyToThreadRequest(BaseModel):
    """The reply, and the thread it goes in."""

    model_config = ConfigDict(extra="forbid")

    channel_id: IdArg = Field(
        ...,
        description="The id of the channel that holds the thread, from list_channels (for example, 'press_floor').",
    )
    post_id: IdArg | None = Field(
        default=None,
        description="The message_id of any message in the thread (for example, 'press_floor/pf0001/pf0001'), from get_channel_history or get_thread_replies. A topic_id also works here. Give exactly one of post_id or topic_id.",
    )
    topic_id: IdArg | None = Field(default=None, description=_TOPIC_ID_SELECTOR)
    message: Annotated[Text, NonBlank] = Field(
        ...,
        description="The text of the reply.",
    )

    @model_validator(mode="after")
    def _validate_selector(self) -> "ReplyToThreadRequest":
        self.post_id, self.topic_id = _one_post_selector(self.post_id, self.topic_id)
        return self


class AddReactionRequest(BaseModel):
    """The reaction, and the message it goes on."""

    model_config = ConfigDict(extra="forbid")

    channel_id: IdArg = Field(
        ...,
        description="The id of the channel that holds the message, from list_channels (for example, 'press_floor').",
    )
    post_id: IdArg | None = Field(
        default=None,
        description="The message_id of the message to react to (for example, 'press_floor/pf0001/pf0001'), from get_channel_history or get_thread_replies. A topic_id here means the message that started that thread. Give exactly one of post_id or topic_id.",
    )
    topic_id: IdArg | None = Field(default=None, description=_TOPIC_ID_SELECTOR)
    emoji_name: Annotated[Line, NonBlank] = Field(
        ...,
        description="The emoji character itself (for example, '\U0001f44d', '\u2764' or '\U0001f389'), not a name such as ':thumbsup:'.",
    )

    @model_validator(mode="after")
    def _validate_selector(self) -> "AddReactionRequest":
        self.post_id, self.topic_id = _one_post_selector(self.post_id, self.topic_id)
        return self


class GetThreadRepliesRequest(BaseModel):
    """The thread to read."""

    model_config = ConfigDict(extra="forbid")

    channel_id: IdArg = Field(
        ...,
        description="The id of the channel that holds the thread, from list_channels (for example, 'press_floor').",
    )
    post_id: IdArg = Field(
        ...,
        description="The message_id or topic_id of the thread, from get_channel_history (for example, 'press_floor/pf0001/pf0001' or 'pf0001').",
    )


class DeletePostRequest(BaseModel):
    """The message to delete."""

    model_config = ConfigDict(extra="forbid")

    channel_id: IdArg = Field(
        ...,
        description="The id of the channel that holds the message, from list_channels (for example, 'press_floor').",
    )
    post_id: IdArg = Field(
        ...,
        description="The message_id of the message to delete (for example, 'press_floor/pf0001/pf0001'). You can delete only messages you posted.",
    )


# Slack's channel-name rule: lowercase letters, digits, hyphens and underscores, at most 80.
_CHANNEL_NAME = re.compile(r"^[a-z0-9_-]{1,80}$")


class RenameChannelRequest(BaseModel):
    """The channel to rename, and its new name."""

    model_config = ConfigDict(extra="forbid")

    channel_id: IdArg = Field(
        ...,
        description="The id of the channel to rename, from list_channels (for example, 'press_floor'). The id stays the same.",
    )
    new_name: str = Field(
        ...,
        description="The new name: lowercase letters, digits, hyphens or underscores, no spaces, at most 80 characters (for example, 'eng-platform'). A leading '#' is ignored.",
    )

    @field_validator("new_name")
    @classmethod
    def _slack_channel_name(cls, value: str) -> str:
        name = value.removeprefix("#")
        if not _CHANNEL_NAME.fullmatch(name):
            raise ValueError(
                "new_name must be lowercase letters, digits, hyphens or underscores, "
                "with no spaces and at most 80 characters"
            )
        return name


class GetUserProfileRequest(BaseModel):
    """The person to look up."""

    model_config = ConfigDict(extra="forbid")

    account: Annotated[Line, NonBlank] = Field(
        ...,
        description="The person's username or full email address, from get_users.",
    )


class GetUsersRequest(BaseModel):
    """Which page of people to list."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(
        default=100,
        ge=1,
        description="How many people to return per page. Default: 100. At least 1.",
    )
    page: int = Field(
        default=0,
        ge=0,
        description="Which page to return, counting from 0. Default: 0.",
    )

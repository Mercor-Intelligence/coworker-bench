"""Meta-tools for LLM agents - consolidated interface with action-based routing."""

from datetime import datetime
from typing import Annotated, Any, Literal

from annotated_types import MaxLen
from app_kit.inputs import IdArg, Line, Text
from app_kit.tool import Refusal, kit_tool
from mcp_schema import FlatBaseModel
from models.calendar import CalendarEventDateTime
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from tools.create_event import CreateEventRequest, create_event_sync
from tools.delete_event import DeleteEventRequest, delete_event_sync
from tools.list_events import ListEventsRequest, list_events_sync
from tools.read_event import ReadEventRequest, read_event_sync
from tools.update_event import UpdateEventRequest, plain_errors, update_event_sync
from utils.config import DEFAULT_LIST_LIMIT, MAX_LIST_LIMIT
from utils.simclock import world_zone


def _update_sync(request: UpdateEventRequest, timezone: str | None = None) -> tuple[str, bool]:
    """Update an event. With `timezone` and no new start or end, the wall times stay and move into that zone.

    Calls run one at a time, so no edit lands between the read and the write.
    """
    if timezone and request.start is None and request.end is None:
        event = read_event_sync(ReadEventRequest(event_id=request.event_id))
        if not (event.start.dateTime and event.end.dateTime):
            raise Refusal(
                "invalid_input",
                "timezone: an all-day event has no time zone to change",
                field="timezone",
            )

        world = world_zone()

        def wall(when: CalendarEventDateTime) -> CalendarEventDateTime:
            moment = datetime.fromisoformat(when.dateTime)
            # Stored in UTC while the world has a zone means a zoneless create; its wall times are the world's.
            if when.timeZone == "UTC" and world is not None and moment.tzinfo is not None:
                moment = moment.astimezone(world)
            naive = moment.replace(tzinfo=None).isoformat()
            return CalendarEventDateTime(dateTime=naive, timeZone=timezone)

        request = request.model_copy(update={"start": wall(event.start), "end": wall(event.end)})
    return update_event_sync(request)


class ActionInfo(BaseModel):
    """Information about an action."""

    model_config = ConfigDict(extra="forbid")
    description: str
    required_params: list[str]
    optional_params: list[str]


class HelpResponse(BaseModel):
    """Help response listing available actions."""

    model_config = ConfigDict(extra="forbid")
    tool_name: str
    description: str
    actions: dict[str, ActionInfo]


class EventDetailsResult(BaseModel):
    """Result from reading an event."""

    model_config = ConfigDict(extra="forbid")
    event: dict[str, Any] = Field(
        ...,
        description="Full event object with id, summary, description, start, end, location, attendees, colorId, reminders, recurrence, created, and updated fields.",
    )


class EventListResult(BaseModel):
    """Result from listing events."""

    model_config = ConfigDict(extra="forbid")
    events: list[dict[str, Any]] = Field(
        ...,
        description="Array of event objects with id, summary, start, end, calendar_id (whose calendar the event lives on) and recurrence (how it repeats, null for a one-off event; a repeating event is listed once, at its first start). Sorted by start time ascending.",
    )
    count: int = Field(
        ...,
        description="Number of events returned in this page (0 to limit). Note: This is NOT the total count of all events in the calendar.",
    )
    page: int = Field(..., description="Current page number (0-indexed) that was returned.")
    limit: int = Field(..., description="Page size that was used for this request.")
    has_more: bool = Field(
        ...,
        description="True if there may be additional events on subsequent pages. False when this is the last page or fewer than limit events were returned.",
    )


class CalendarInput(FlatBaseModel):
    """What to do, and the event details it needs."""

    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "help",
        "create",
        "read",
        "update",
        "delete",
        "list",
    ] = Field(
        ...,
        description="What to do: 'help', 'create', 'read', 'update', 'delete' or 'list'. 'help' lists the arguments each one needs.",
    )

    event_id: IdArg | None = Field(
        None,
        description="The event's id, from list or create. Needed for read, update and delete.",
    )

    summary: Annotated[Line, MaxLen(500)] | None = Field(
        None,
        description="The event's title, at most 500 characters (for example, 'Team Meeting'). Needed for create.",
    )
    description: Annotated[Text, MaxLen(8000)] | None = Field(
        None,
        description="Notes about the event, at most 8000 characters.",
    )
    location: Annotated[Line, MaxLen(500)] | None = Field(
        None,
        description="Where the event is: a room or a meeting link, at most 500 characters (for example, 'Room 101').",
    )

    start_date: str | None = Field(
        None,
        description="The first day of an all-day event, as YYYY-MM-DD (for example, '2024-03-15'). Give start_date or start_datetime, not both. Create needs one of them.",
    )
    start_datetime: str | None = Field(
        None,
        description="When a timed event starts, as YYYY-MM-DDTHH:MM:SS with a UTC offset (for example, '2024-03-15T09:00:00-05:00'). A time with no offset is in `timezone` if given, else in the workplace's local time. Give start_date or start_datetime, not both. Create needs one of them.",
    )
    end_date: str | None = Field(
        None,
        description="The day after an all-day event's last day, as YYYY-MM-DD. For a one-day event on 2024-03-15, pass '2024-03-16'. Give end_date or end_datetime, not both. Create needs one of them.",
    )
    end_datetime: str | None = Field(
        None,
        description="When a timed event ends, as YYYY-MM-DDTHH:MM:SS with a UTC offset (for example, '2024-03-15T10:00:00-05:00'). A time with no offset is in `timezone` if given, else in the workplace's local time. Give end_date or end_datetime, not both. Create needs one of them.",
    )
    timezone: str | None = Field(
        None,
        description="The time zone for start_datetime and end_datetime, as a name such as 'America/New_York' or 'Europe/London'. A time with no UTC offset is read as a time in this zone. On update, a timezone given alone keeps the event's wall times and moves them into this zone.",
    )

    attendees: list[str] | None = Field(
        None,
        description="The email addresses of the people invited (for example, ['john@example.com', 'jane@example.com']). On update, this list replaces the old one.",
    )

    page: int | None = Field(
        None,
        description="For list: which page to return, counting from 0. Default: 0.",
    )
    limit: int | None = Field(
        None,
        description="For list: how many events per page. Default: 50. From 1 to 100.",
    )
    calendar_id: IdArg | None = Field(
        None,
        description="For list: only list events from this calendar. You can see every calendar except one limited to people you are not among. 'calendar' is the shared team calendar, and a person may have their own (for example, 'jordan' for Jordan). Leave it unset to list events from all calendars.",
    )


class CalendarOutput(BaseModel):
    """What the calendar tool did."""

    model_config = ConfigDict(extra="forbid")

    action: str = Field(
        ...,
        description="The action that was done (for example, 'create', 'read', 'list').",
    )
    id: str | None = Field(
        None,
        description="The id of the event a create, update or delete wrote. Null for help, read and list.",
    )
    changed: bool | None = Field(
        None,
        description="True when a create, update or delete changed the calendar. Null for help, read and list.",
    )
    help: HelpResponse | None = Field(
        None,
        description="When action='help': the arguments each action takes.",
    )
    read: EventDetailsResult | None = Field(
        None,
        description="When action='read': the event, with all its details (id, summary, description, start, end, location, attendees, etc.).",
    )
    list: EventListResult | None = Field(
        None,
        description="When action='list': events (array), count (number in this page), page, limit, and has_more.",
    )


CALENDAR_HELP = HelpResponse(
    tool_name="calendar",
    description="Calendar operations: create, read, update, delete, and list events.",
    actions={
        "help": ActionInfo(
            description="List all available actions",
            required_params=[],
            optional_params=[],
        ),
        "create": ActionInfo(
            description=(
                "Create a new calendar event. "
                "Must provide start time (start_date OR start_datetime) and "
                "end time (end_date OR end_datetime)."
            ),
            required_params=[
                "summary",
                "start_date|start_datetime",
                "end_date|end_datetime",
            ],
            optional_params=[
                "description",
                "location",
                "timezone",
                "attendees",
            ],
        ),
        "read": ActionInfo(
            description="Read a calendar event by ID",
            required_params=["event_id"],
            optional_params=[],
        ),
        "update": ActionInfo(
            description="Update an existing event",
            required_params=["event_id"],
            optional_params=[
                "summary",
                "description",
                "location",
                "start_date",
                "start_datetime",
                "end_date",
                "end_datetime",
                "timezone",
                "attendees",
            ],
        ),
        "delete": ActionInfo(
            description="Delete a calendar event",
            required_params=["event_id"],
            optional_params=[],
        ),
        "list": ActionInfo(
            description="List calendar events with pagination. All calendars in the workspace are visible ('calendar' = shared team calendar, '<name>' = that person's calendar); filter with calendar_id to check one person's schedule.",
            required_params=[],
            optional_params=["page", "limit", "calendar_id"],
        ),
    },
)


def _invalid(text: str, field: str) -> Refusal:
    return Refusal("invalid_input", text, field=field)


def _act(request: CalendarInput) -> CalendarOutput:
    match request.action:
        case "help":
            return CalendarOutput(action="help", help=CALENDAR_HELP)

        case "create":
            if not request.summary:
                raise _invalid("Required: summary", "summary")

            if not request.start_date and not request.start_datetime:
                raise _invalid("Required: start_date or start_datetime", "start_date")
            if request.start_date and request.start_datetime:
                raise _invalid("Cannot specify both start_date and start_datetime", "start_date")

            if not request.end_date and not request.end_datetime:
                raise _invalid("Required: end_date or end_datetime", "end_date")
            if request.end_date and request.end_datetime:
                raise _invalid("Cannot specify both end_date and end_datetime", "end_date")

            start = None
            end = None
            if request.start_date:
                start = {"date": request.start_date}
            else:
                start = {"dateTime": request.start_datetime}
                if request.timezone:
                    start["timeZone"] = request.timezone

            if request.end_date:
                end = {"date": request.end_date}
            else:
                end = {"dateTime": request.end_datetime}
                if request.timezone:
                    end["timeZone"] = request.timezone

            req = CreateEventRequest(
                summary=request.summary,
                description=request.description,
                location=request.location,
                start=start,
                end=end,
                attendees=([{"email": e} for e in request.attendees] if request.attendees else None),
            )
            event_id = create_event_sync(req)
            return CalendarOutput(action="create", id=event_id, changed=True)

        case "read":
            if not request.event_id:
                raise _invalid("Required: event_id", "event_id")
            event = read_event_sync(ReadEventRequest(event_id=request.event_id))
            return CalendarOutput(action="read", read=EventDetailsResult(event=event.model_dump()))

        case "update":
            if not request.event_id:
                raise _invalid("Required: event_id", "event_id")
            changes = (
                request.summary,
                request.description,
                request.location,
                request.start_date,
                request.start_datetime,
                request.end_date,
                request.end_datetime,
                request.attendees,
                request.timezone,
            )
            if all(value is None for value in changes):
                raise Refusal(
                    "invalid_input",
                    "There is nothing to change: name at least one of summary, description, "
                    "location, a start, an end, attendees or timezone",
                )

            if request.start_date and request.start_datetime:
                raise _invalid("Cannot specify both start_date and start_datetime", "start_date")

            if request.end_date and request.end_datetime:
                raise _invalid("Cannot specify both end_date and end_datetime", "end_date")

            start = None
            end = None
            if request.start_date:
                start = {"date": request.start_date}
            elif request.start_datetime:
                start = {"dateTime": request.start_datetime}
                if request.timezone:
                    start["timeZone"] = request.timezone

            if request.end_date:
                end = {"date": request.end_date}
            elif request.end_datetime:
                end = {"dateTime": request.end_datetime}
                if request.timezone:
                    end["timeZone"] = request.timezone

            req = UpdateEventRequest(
                event_id=request.event_id,
                summary=request.summary,
                description=request.description,
                location=request.location,
                start=start,
                end=end,
                # An empty list clears the attendees; only a missing list keeps them.
                attendees=([{"email": e} for e in request.attendees] if request.attendees is not None else None),
            )
            event_id, changed = _update_sync(req, request.timezone)
            return CalendarOutput(action="update", id=event_id, changed=changed)

        case "delete":
            if not request.event_id:
                raise _invalid("Required: event_id", "event_id")
            event_id = delete_event_sync(DeleteEventRequest(event_id=request.event_id))
            return CalendarOutput(action="delete", id=event_id, changed=True)

        case "list":
            if request.page is not None and request.page < 0:
                raise _invalid("page: must be 0 or more", "page")
            if request.limit is not None and not 1 <= request.limit <= MAX_LIST_LIMIT:
                raise _invalid(f"limit: must be from 1 to {MAX_LIST_LIMIT}", "limit")
            page = request.page or 0
            limit = request.limit or DEFAULT_LIST_LIMIT
            offset = page * limit

            req = ListEventsRequest(
                limit=limit,
                offset=offset,
                calendar_id=request.calendar_id,
            )
            events = [e.model_dump() for e in list_events_sync(req)]
            return CalendarOutput(
                action="list",
                list=EventListResult(
                    events=events,
                    count=len(events),
                    page=page,
                    limit=limit,
                    has_more=len(events) == limit,
                ),
            )

        case _:
            raise Refusal("invalid_input", f"Unknown action: {request.action}", field="action")


@kit_tool(data=CalendarOutput)
def calendar(request: CalendarInput) -> CalendarOutput:
    """Create, read, update, delete or list calendar events. Choose with action. New events
    go on the shared team calendar."""
    try:
        return _act(request)
    except Refusal:
        raise
    except ValidationError as exc:
        # One plain line per problem rather than pydantic's multi-line text.
        raise Refusal("invalid_input", plain_errors(exc)) from None
    except Exception as exc:
        raise Refusal("internal", f"The calendar tool failed ({type(exc).__name__}).") from None


class SchemaInput(FlatBaseModel):
    """Which part of the calendar tool to describe."""

    model_config = ConfigDict(extra="forbid")
    model: str = Field(
        ...,
        description="Which part to describe: 'input', 'output', 'EventDetailsResult' or 'EventListResult'.",
    )


class SchemaOutput(BaseModel):
    """Output for schema introspection."""

    model_config = ConfigDict(extra="forbid")
    model: str = Field(..., description="The model name that was requested (echoed back).")
    json_schema: dict[str, Any] = Field(
        ...,
        description="JSON Schema object describing the model's structure, types, and constraints.",
    )


SCHEMAS: dict[str, type[FlatBaseModel | BaseModel]] = {
    "input": CalendarInput,
    "output": CalendarOutput,
    "EventDetailsResult": EventDetailsResult,
    "EventListResult": EventListResult,
}


@kit_tool(data=SchemaOutput)
def calendar_schema(request: SchemaInput) -> SchemaOutput:
    """Get the JSON schema of the calendar tool's arguments or of its results."""
    if request.model not in SCHEMAS:
        available = ", ".join(sorted(SCHEMAS.keys()))
        raise Refusal("invalid_input", f"Unknown model. Available: {available}", field="model")
    return SchemaOutput(
        model=request.model,
        json_schema=SCHEMAS[request.model].model_json_schema(),
    )

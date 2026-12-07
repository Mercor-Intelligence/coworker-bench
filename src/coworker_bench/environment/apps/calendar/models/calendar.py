import re
from datetime import date, datetime
from re import Pattern
from typing import ClassVar, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mcp_schema import FlatBaseModel
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from utils.config import (
    DEFAULT_LIST_LIMIT,
    MAX_DESCRIPTION_LENGTH,
    MAX_LIST_LIMIT,
    MAX_LOCATION_LENGTH,
    MAX_SUMMARY_LENGTH,
)
from utils.simclock import world_zone


class CalendarEventAttendee(BaseModel):
    """Model for an event attendee."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(
        ...,
        description="Attendee's email address. REQUIRED. Must be valid email format (e.g., 'user@example.com').",
    )
    displayName: str | None = Field(
        None,
        description="Attendee's display name shown in calendar UI. Optional. (e.g., 'John Doe', 'Marketing Team')",
    )
    responseStatus: Literal["needsAction", "declined", "tentative", "accepted"] | None = Field(
        None,
        description="Attendee's RSVP status. Optional. Valid values: 'needsAction' (no response yet), 'declined', 'tentative', 'accepted'.",
    )

    _EMAIL_PATTERN: ClassVar[Pattern[str]] = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        if not value or not cls._EMAIL_PATTERN.match(value):
            raise ValueError("Invalid email address")
        return value


class CalendarEventReminder(BaseModel):
    """Model for an event reminder override."""

    model_config = ConfigDict(extra="forbid")

    method: Literal["email", "popup"] = Field(
        ...,
        description="How to deliver the reminder. Valid values: 'email' (send email notification), 'popup' (show browser/app popup).",
    )
    minutes: int = Field(
        ...,
        description="Minutes before event start to trigger reminder. Must be >= 0. (e.g., 10 for 10 minutes before, 1440 for 1 day before)",
        ge=0,
    )


class CalendarEventDateTime(BaseModel):
    """Model for event date/time."""

    model_config = ConfigDict(extra="forbid")

    dateTime: str | None = Field(
        None,
        description="ISO 8601 datetime string with timezone offset (e.g., '2024-03-15T09:00:00-05:00', '2024-03-15T14:00:00Z'). Use for timed events. Mutually exclusive with 'date'.",
    )
    date: str | None = Field(
        None,
        description="Date string in YYYY-MM-DD format (e.g., '2024-03-15'). Use for all-day events. For end dates, this is EXCLUSIVE (event ends at midnight before this date). Mutually exclusive with 'dateTime'.",
    )
    timeZone: str | None = Field(
        None,
        description="IANA timezone identifier (e.g., 'America/New_York', 'Europe/London', 'UTC'). Optional - used to interpret dateTime if no offset specified.",
    )

    @model_validator(mode="after")
    def validate_date_or_datetime(self):
        if self.dateTime and self.date:
            raise ValueError("Cannot specify both dateTime and date")
        if not self.dateTime and not self.date:
            raise ValueError("Must specify either dateTime or date")
        return self

    @field_validator("dateTime")
    @classmethod
    def _validate_datetime(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return value
        except ValueError as e:
            raise ValueError(f"Invalid ISO datetime format: {value}") from e

    @field_validator("date")
    @classmethod
    def _validate_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            datetime.strptime(value, "%Y-%m-%d")
            return value
        except ValueError as e:
            raise ValueError(f"Invalid date format (expected YYYY-MM-DD): {value}") from e


def _moment(when: CalendarEventDateTime) -> date | datetime:
    if when.date:
        return datetime.strptime(when.date, "%Y-%m-%d").date()
    moment = datetime.fromisoformat(when.dateTime or "")
    if moment.tzinfo is None and when.timeZone:
        try:
            moment = moment.replace(tzinfo=ZoneInfo(when.timeZone))
        except (ZoneInfoNotFoundError, ValueError):
            pass
    # A time with no offset or zone is a wall time in the world's zone, as stored.
    if moment.tzinfo is None and not when.timeZone and (world := world_zone()) is not None:
        moment = moment.replace(tzinfo=world)
    return moment


def mixes_date_and_time(start: CalendarEventDateTime, end: CalendarEventDateTime) -> bool:
    """True when one end is a date (all day) and the other a time. A calendar file cannot hold that
    pair, and the two cannot be put in order."""
    return bool(start.date) != bool(end.date)


def ends_before_it_starts(start: CalendarEventDateTime, end: CalendarEventDateTime) -> bool:
    """True when the end is earlier than the start.

    A time with no zone is read in the world's zone. A pair that still cannot be compared (a date
    with a time, or a time with a zone and one without when the world has no zone) is let through,
    since there is no safe way to order it.
    """
    begins, ends = _moment(start), _moment(end)
    if type(begins) is not type(ends):
        return False
    if isinstance(begins, datetime) and isinstance(ends, datetime) and (begins.tzinfo is None) != (ends.tzinfo is None):
        return False
    return ends < begins


class CalendarEventReminders(BaseModel):
    """Model for event reminders."""

    model_config = ConfigDict(extra="forbid")

    useDefault: bool = Field(
        default=True,
        description="If true, use the calendar's default reminder settings. If false, use custom 'overrides' array. Default: true.",
    )
    overrides: list[CalendarEventReminder] | None = Field(
        None,
        description="Array of custom reminder objects. Each has 'method' ('email' or 'popup') and 'minutes' (integer >= 0, minutes before event start). Ignored if useDefault is true.",
    )


class CalendarOutputEvent(BaseModel):
    """Output model for a complete calendar event (standard JSON Schema for jsonschema.validate)."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        ...,
        description="Unique event identifier in format 'YYYYMMDD_HHMMSS_microseconds_random6chars' (e.g., '20240315_090000_123456_abc123')",
    )
    summary: str | None = Field(
        None,
        description="Title of the event, max 500 characters. May be null if no title was set.",
    )
    description: str | None = Field(
        None,
        description="Detailed description of the event, max 8000 characters. Null if not provided.",
    )
    start: CalendarEventDateTime = Field(
        ...,
        description="Event start time object. Contains either 'dateTime' (ISO 8601 with timezone, e.g., '2024-03-15T09:00:00-05:00') OR 'date' (YYYY-MM-DD for all-day events). May include 'timeZone' (e.g., 'America/New_York').",
    )
    end: CalendarEventDateTime = Field(
        ...,
        description="Event end time object. Contains either 'dateTime' (ISO 8601 with timezone, e.g., '2024-03-15T10:00:00-05:00') OR 'date' (YYYY-MM-DD for all-day events, exclusive). May include 'timeZone' (e.g., 'America/New_York').",
    )
    location: str | None = Field(
        None,
        description="Physical location or virtual meeting link, max 500 characters. Null if not provided.",
    )
    attendees: list[CalendarEventAttendee] | None = Field(
        None,
        description="List of attendee objects, each with 'email' (string), optional 'displayName' (string), and optional 'responseStatus' ('needsAction', 'declined', 'tentative', or 'accepted'). Null if no attendees.",
    )
    colorId: str | None = Field(
        None,
        description="Google Calendar color ID string ('1'-'11'). Null if using default color.",
    )
    reminders: CalendarEventReminders | None = Field(
        None,
        description="Reminder settings object with 'useDefault' (boolean) and optional 'overrides' array of {method, minutes}. Null if not set.",
    )
    recurrence: list[str] | None = Field(
        None,
        description="How the event repeats, as RFC 5545 lines: RRULE, and EXDATE for skipped dates (e.g., ['RRULE:FREQ=WEEKLY;BYDAY=MO', 'EXDATE;TZID=America/New_York:20250317T100000']). Null for non-recurring events.",
    )
    created: str = Field(
        ...,
        description="ISO 8601 timestamp of event creation (e.g., '2024-03-15T09:00:00.123456'). Server-generated, immutable.",
    )
    updated: str = Field(
        ...,
        description="ISO 8601 timestamp of last modification (e.g., '2024-03-15T10:30:00.654321'). Updates automatically on each change.",
    )
    calendar_id: str | None = Field(
        None,
        description="Which calendar this event lives on — the calendar file's name (e.g., 'calendar' for the shared team calendar, 'jordan' for Jordan's personal calendar). Everyone's calendars are visible, like a company calendar system.",
    )

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, value: str | None) -> str | None:
        if value is not None and len(value) > MAX_SUMMARY_LENGTH:
            raise ValueError(f"Summary must be {MAX_SUMMARY_LENGTH} characters or less")
        return value

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        if value is not None and len(value) > MAX_DESCRIPTION_LENGTH:
            raise ValueError(f"Description must be {MAX_DESCRIPTION_LENGTH} characters or less")
        return value

    @field_validator("location")
    @classmethod
    def _validate_location(cls, value: str | None) -> str | None:
        if value is not None and len(value) > MAX_LOCATION_LENGTH:
            raise ValueError(f"Location must be {MAX_LOCATION_LENGTH} characters or less")
        return value

    def __str__(self) -> str:
        """Format event data for display."""
        lines = [
            f"Event ID: {self.id}",
            f"Summary: {self.summary or 'N/A'}",
        ]

        if self.calendar_id:
            lines.append(f"Calendar: {self.calendar_id}")

        if self.description:
            lines.append(f"Description: {self.description}")

        if self.start.dateTime:
            lines.append(f"Start: {self.start.dateTime}")
        else:
            lines.append(f"Start Date: {self.start.date}")

        if self.end.dateTime:
            lines.append(f"End: {self.end.dateTime}")
        else:
            lines.append(f"End Date: {self.end.date}")

        if self.location:
            lines.append(f"Location: {self.location}")

        if self.attendees:
            lines.append(f"Attendees ({len(self.attendees)}):")
            for attendee in self.attendees:
                status = f" [{attendee.responseStatus}]" if attendee.responseStatus else ""
                name = attendee.displayName or attendee.email
                lines.append(f"  - {name}{status}")

        if self.reminders:
            lines.append(f"Reminders: {'Default' if self.reminders.useDefault else 'Custom'}")
            if self.reminders.overrides:
                for reminder in self.reminders.overrides:
                    lines.append(f"  - {reminder.method}: {reminder.minutes} minutes before")

        if self.recurrence:
            lines.append("Recurrence:")
            for rule in self.recurrence:
                lines.append(f"  - {rule}")

        lines.extend(
            [
                f"Created: {self.created}",
                f"Updated: {self.updated}",
            ]
        )

        return "\n".join(lines)


class EventSummary(BaseModel):
    """Summary model for listing events."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(
        ...,
        description="Unique event identifier. Use this to call read_event, update_event, or delete_event.",
    )
    summary: str | None = Field(None, description="Event title. May be null if no title was set for the event.")
    start: CalendarEventDateTime = Field(
        ...,
        description="Start time object with either 'dateTime' (ISO 8601 string) or 'date' (YYYY-MM-DD for all-day events).",
    )
    end: CalendarEventDateTime = Field(
        ...,
        description="End time object with either 'dateTime' (ISO 8601 string) or 'date' (YYYY-MM-DD for all-day events, exclusive).",
    )
    calendar_id: str | None = Field(
        None,
        description="Which calendar this event lives on — 'calendar' for the shared team calendar, or a person's calendar (e.g., 'jordan').",
    )
    recurrence: list[str] | None = Field(
        None,
        description="How the event repeats, as RFC 5545 lines (e.g., ['RRULE:FREQ=WEEKLY;BYDAY=MO']). The list shows a repeating event once, at its first start. Null for a one-off event.",
    )

    def __str__(self) -> str:
        """Format event summary for display."""
        start_str = self.start.dateTime or self.start.date or "N/A"
        end_str = self.end.dateTime or self.end.date or "N/A"
        cal_str = f"\nCalendar: {self.calendar_id}" if self.calendar_id else ""
        return f"Event ID: {self.id}\nSummary: {self.summary or 'N/A'}{cal_str}\nStart: {start_str}\nEnd: {end_str}"


class CreateEventRequest(FlatBaseModel):
    """Request model for creating an event (wraps CreateEventInput)."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(
        ...,
        description="Title of the event, max 500 characters (e.g., 'Team Standup Meeting', 'Doctor Appointment')",
    )
    description: str | None = Field(
        None,
        description="Detailed description of the event, max 8000 characters. Optional. (e.g., 'Discuss Q1 roadmap and assign action items')",
    )
    start: CalendarEventDateTime = Field(
        ...,
        description="Event start time as a dict. For all-day events use {'date': 'YYYY-MM-DD'}. For timed events use {'dateTime': 'YYYY-MM-DDTHH:MM:SS', 'timeZone': 'America/New_York'}. Provide exactly one of 'date' or 'dateTime', not both.",
    )
    end: CalendarEventDateTime = Field(
        ...,
        description="Event end time as a dict. For all-day events use {'date': 'YYYY-MM-DD'} (end date is exclusive). For timed events use {'dateTime': 'YYYY-MM-DDTHH:MM:SS', 'timeZone': 'America/New_York'}. Provide exactly one of 'date' or 'dateTime', not both.",
    )
    location: str | None = Field(
        None,
        description="Physical location or virtual meeting link, max 500 characters. Optional. (e.g., 'Conference Room A', 'https://zoom.us/j/123456789')",
    )
    attendees: list[CalendarEventAttendee] | None = Field(
        None,
        description="List of attendees to invite. Each attendee object must contain 'email' (required, e.g., 'john@example.com'), optional 'displayName' (e.g., 'John Doe'), and optional 'responseStatus' ('needsAction', 'declined', 'tentative', or 'accepted')",
    )
    colorId: str | None = Field(
        None,
        description="Google Calendar color ID as a string. Valid values: '1' (lavender), '2' (sage), '3' (grape), '4' (flamingo), '5' (banana), '6' (tangerine), '7' (peacock), '8' (graphite), '9' (blueberry), '10' (basil), '11' (tomato). Optional.",
    )
    reminders: CalendarEventReminders | None = Field(
        None,
        description="Reminder settings. Object with 'useDefault' (boolean, default true) and optional 'overrides' array. Each override has 'method' ('email' or 'popup') and 'minutes' (integer >= 0, minutes before event)",
    )
    recurrence: list[str] | None = Field(
        None,
        description="List of recurrence rules in RFC 5545 RRULE format. Optional. (e.g., ['RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR'] for Mon/Wed/Fri weekly, ['RRULE:FREQ=DAILY;COUNT=5'] for 5 days)",
    )

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Summary cannot be empty")
        if len(value) > MAX_SUMMARY_LENGTH:
            raise ValueError(f"Summary must be {MAX_SUMMARY_LENGTH} characters or less")
        return value

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        if value is not None and len(value) > MAX_DESCRIPTION_LENGTH:
            raise ValueError(f"Description must be {MAX_DESCRIPTION_LENGTH} characters or less")
        return value

    @field_validator("location")
    @classmethod
    def _validate_location(cls, value: str | None) -> str | None:
        if value is not None and len(value) > MAX_LOCATION_LENGTH:
            raise ValueError(f"Location must be {MAX_LOCATION_LENGTH} characters or less")
        return value


class UpdateEventRequest(FlatBaseModel):
    """Request model for updating an event."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(
        ...,
        description="Unique identifier of the event to update. Format: 'YYYYMMDD_HHMMSS_microseconds_random6chars' (e.g., '20240315_090000_123456_abc123'). Obtain from create_event or list_events results. Required.",
    )
    summary: str | None = Field(
        None,
        description="New title for the event, max 500 characters. Optional - omit to keep existing value. Cannot be empty string.",
    )
    description: str | None = Field(
        None,
        description="New description, max 8000 characters. Optional - omit to keep existing value.",
    )
    start: CalendarEventDateTime | None = Field(
        None,
        description="New start time as a dict. For all-day events use {'date': 'YYYY-MM-DD'}. For timed events use {'dateTime': 'YYYY-MM-DDTHH:MM:SS', 'timeZone': 'America/New_York'}. Provide exactly one of 'date' or 'dateTime', not both. Omit to keep existing.",
    )
    end: CalendarEventDateTime | None = Field(
        None,
        description="New end time as a dict. For all-day events use {'date': 'YYYY-MM-DD'} (end date is exclusive). For timed events use {'dateTime': 'YYYY-MM-DDTHH:MM:SS', 'timeZone': 'America/New_York'}. Provide exactly one of 'date' or 'dateTime', not both. Omit to keep existing.",
    )
    location: str | None = Field(
        None,
        description="New location, max 500 characters. Optional - omit to keep existing value.",
    )
    attendees: list[CalendarEventAttendee] | None = Field(
        None,
        description="New attendee list (replaces existing). Each attendee object has 'email' (required), optional 'displayName', optional 'responseStatus'. Omit to keep existing attendees.",
    )
    colorId: str | None = Field(
        None,
        description="New color ID string ('1'-'11'). Optional - omit to keep existing color.",
    )
    reminders: CalendarEventReminders | None = Field(
        None,
        description="New reminder settings (replaces existing). Object with 'useDefault' (boolean) and optional 'overrides' array. Omit to keep existing.",
    )
    recurrence: list[str] | None = Field(
        None,
        description="New recurrence rules in RFC 5545 format (replaces existing). Omit to keep existing recurrence.",
    )

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, value: str | None) -> str | None:
        if value is not None:
            if not value.strip():
                raise ValueError("Summary cannot be empty")
            if len(value) > MAX_SUMMARY_LENGTH:
                raise ValueError(f"Summary must be {MAX_SUMMARY_LENGTH} characters or less")
        return value

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        if value is not None and len(value) > MAX_DESCRIPTION_LENGTH:
            raise ValueError(f"Description must be {MAX_DESCRIPTION_LENGTH} characters or less")
        return value

    @field_validator("location")
    @classmethod
    def _validate_location(cls, value: str | None) -> str | None:
        if value is not None and len(value) > MAX_LOCATION_LENGTH:
            raise ValueError(f"Location must be {MAX_LOCATION_LENGTH} characters or less")
        return value


class ReadEventRequest(FlatBaseModel):
    """Request model for reading an event."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(
        ...,
        description="Unique event identifier to retrieve. Format: 'YYYYMMDD_HHMMSS_microseconds_random6chars' (e.g., '20240315_090000_123456_abc123'). Obtain from create_event response or list_events results.",
    )


class DeleteEventRequest(FlatBaseModel):
    """Request model for deleting an event."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(
        ...,
        description="Unique identifier of the event to permanently delete. Format: 'YYYYMMDD_HHMMSS_microseconds_random6chars' (e.g., '20240315_090000_123456_abc123'). Obtain from create_event or list_events results. This action cannot be undone.",
    )


class ListEventsRequest(FlatBaseModel):
    """Request model for listing events."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(
        default=DEFAULT_LIST_LIMIT,
        description="Maximum number of events to return per page. Default: 50. Range: 1-100. (e.g., 10 for a short list, 100 for maximum)",
        ge=1,
        le=MAX_LIST_LIMIT,
    )
    offset: int = Field(
        default=0,
        description="Number of events to skip for pagination. Default: 0. Use with limit (e.g., offset=20 with limit=10 returns events 21-30).",
        ge=0,
    )
    calendar_id: str | None = Field(
        default=None,
        description="Only list events from this calendar. Every calendar in the workspace is visible: 'calendar' is the shared team calendar, and each person may have their own (e.g., 'jordan' — useful to check a coworker's availability). Omit to list events from ALL calendars.",
    )

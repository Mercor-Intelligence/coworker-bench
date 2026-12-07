from datetime import datetime

from app_kit.tool import Refusal
from models.calendar import (
    CalendarEventAttendee,
    CalendarOutputEvent,
    UpdateEventRequest,
    ends_before_it_starts,
    mixes_date_and_time,
)
from pydantic import ValidationError
from utils.ical import (
    find_event_in_calendars,
    ical_event_to_calendar_event,
    update_event_in_calendar,
)
from utils.simclock import now as clock_now
from utils.simclock import world_zone


def _keep_known_details(
    new: list[CalendarEventAttendee], old: list[CalendarEventAttendee]
) -> list[CalendarEventAttendee]:
    """An attendee who stays on the event keeps their reply and name unless the update gives new ones.

    Attendees arrive as bare emails, so without this every edit to the list would reset every reply.
    """
    before = {a.email.lower(): a for a in old}
    kept = []
    for attendee in new:
        known = before.get(attendee.email.lower())
        if known:
            attendee = attendee.model_copy(
                update={
                    "displayName": attendee.displayName or known.displayName,
                    "responseStatus": attendee.responseStatus or known.responseStatus,
                }
            )
        kept.append(attendee)
    return kept


def plain_errors(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, err['loc'])) or 'input'}: {err['msg'].removeprefix('Value error, ')}"
        for err in exc.errors()
    )


def update_event_sync(request: UpdateEventRequest) -> tuple[str, bool]:
    """Returns the event's id and whether anything changed. An update that sets every field to its current value leaves the event, and its last-modified time, alone."""
    result = find_event_in_calendars(request.event_id)

    if not result:
        raise Refusal("not_found", f"Event not found with ID: {request.event_id}", field="event_id")

    try:
        _, ical_event, _ = result
        existing_event = ical_event_to_calendar_event(ical_event)
    except Exception as e:
        raise Refusal("internal", f"The calendar could not be changed ({type(e).__name__}).") from None

    update_data = request.model_dump(exclude_none=True, exclude={"event_id"})
    if request.attendees is not None and existing_event.attendees:
        update_data["attendees"] = [
            a.model_dump() for a in _keep_known_details(request.attendees, existing_event.attendees)
        ]

    updated_event_dict = existing_event.model_dump()
    # A new wall time with no offset or zone takes the event's existing zone; otherwise the update would drop it.
    # An event stored in UTC while the world has a zone was a zoneless create, so its wall times are the world's.
    world = world_zone()
    for side in ("start", "end"):
        given, before = update_data.get(side), getattr(existing_event, side)
        if (
            given
            and given.get("dateTime")
            and not given.get("timeZone")
            and before.timeZone
            and not (before.timeZone == "UTC" and world is not None)
            and datetime.fromisoformat(given["dateTime"]).tzinfo is None
        ):
            given["timeZone"] = before.timeZone
    updated_event_dict.update(update_data)
    updated_event_dict["updated"] = clock_now().isoformat()

    try:
        updated_event = CalendarOutputEvent.model_validate(updated_event_dict)
    except ValidationError as e:
        raise Refusal("invalid_input", plain_errors(e)) from None

    # Only the sides this update sets are checked, so an event already stored mixed can still take other edits.
    moved = [side for side in ("start", "end") if side in update_data]
    if moved and mixes_date_and_time(updated_event.start, updated_event.end):
        side = moved[0]
        raise Refusal(
            "invalid_input",
            f"{side}: the start and end must both be dates (an all-day event) or both be times; change both together",
            field=side,
        )
    if ends_before_it_starts(updated_event.start, updated_event.end):
        raise Refusal(
            "invalid_input",
            "end: the event ends before it starts",
            field="end",
        )

    before = existing_event.model_dump(exclude={"updated"})
    if updated_event.model_dump(exclude={"updated"}) == before:
        return request.event_id, False

    try:
        success = update_event_in_calendar(updated_event, set(update_data))
    except ValueError as exc:
        raise Refusal("invalid_input", str(exc)) from None
    except Exception as exc:
        raise Refusal("internal", f"The calendar could not be changed ({type(exc).__name__}).") from None
    if not success:
        raise Refusal("not_found", "Event could not be found or updated")

    return request.event_id, True

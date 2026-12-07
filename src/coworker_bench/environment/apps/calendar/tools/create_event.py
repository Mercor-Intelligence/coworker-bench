import random
import string

from app_kit.tool import Refusal
from loguru import logger
from models.calendar import (
    CalendarOutputEvent,
    CreateEventRequest,
    ends_before_it_starts,
    mixes_date_and_time,
)
from pydantic import ValidationError
from utils.ical import add_event_to_calendar
from utils.simclock import now as clock_now


def generate_event_id() -> str:
    timestamp = clock_now().strftime("%Y%m%d_%H%M%S_%f")
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return f"{timestamp}_{suffix}"


def create_event_sync(request: CreateEventRequest) -> str:
    if mixes_date_and_time(request.start, request.end):
        raise Refusal(
            "invalid_input",
            "end: the start and end must both be dates (an all-day event) or both be times",
            field="end",
        )
    if ends_before_it_starts(request.start, request.end):
        raise Refusal("invalid_input", "end: the event ends before it starts", field="end")
    try:
        timestamp = clock_now()
        event_id = generate_event_id()

        event_data = CalendarOutputEvent(
            id=event_id,
            summary=request.summary,
            description=request.description,
            start=request.start,
            end=request.end,
            location=request.location,
            attendees=request.attendees,
            colorId=request.colorId,
            reminders=request.reminders,
            recurrence=request.recurrence,
            created=timestamp.isoformat(),
            updated=timestamp.isoformat(),
        )

        logger.info(f"adding event to calendar: {event_data}")
        add_event_to_calendar(event_data)

        return event_id
    except ValidationError as e:
        error_messages = "; ".join([f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()])
        raise Refusal("invalid_input", error_messages) from None
    except PermissionError as exc:
        raise Refusal("forbidden", str(exc)) from None
    except ValueError as exc:
        raise Refusal("invalid_input", str(exc)) from None
    except Exception as exc:
        raise Refusal("internal", f"The calendar could not be changed ({type(exc).__name__}).") from None

from app_kit.tool import Refusal
from models.calendar import CalendarOutputEvent, ReadEventRequest
from pydantic import ValidationError
from utils.ical import calendar_id_for, find_event_in_calendars, ical_event_to_calendar_event


def read_event_sync(request: ReadEventRequest) -> CalendarOutputEvent:
    result = find_event_in_calendars(request.event_id)

    if not result:
        raise Refusal("not_found", f"Event not found with ID: {request.event_id}", field="event_id")

    try:
        _, ical_event, ical_file = result
        event = ical_event_to_calendar_event(ical_event)
        event.calendar_id = calendar_id_for(ical_file)
        return event
    except ValidationError as e:
        error_messages = "; ".join([f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()])
        raise Refusal("internal", f"Event data validation failed: {error_messages}") from None
    except Exception as e:
        raise Refusal("internal", f"The event could not be read ({type(e).__name__}).") from None

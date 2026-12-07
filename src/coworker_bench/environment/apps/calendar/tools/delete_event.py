from app_kit.tool import Refusal
from models.calendar import DeleteEventRequest
from utils.ical import delete_event_from_calendar


def delete_event_sync(request: DeleteEventRequest) -> str:
    try:
        success = delete_event_from_calendar(request.event_id)
    except Exception as exc:
        raise Refusal("internal", f"The calendar could not be changed ({type(exc).__name__}).") from None
    if not success:
        raise Refusal("not_found", f"Event not found with ID: {request.event_id}", field="event_id")
    return request.event_id

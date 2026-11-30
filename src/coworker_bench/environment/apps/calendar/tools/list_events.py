from datetime import UTC, datetime

from app_kit.tool import Refusal
from models.calendar import (
    CalendarOutputEvent,
    EventSummary,
    ListEventsRequest,
)
from utils.ical import get_all_events
from utils.simclock import world_zone


def parse_event_start_time(event: CalendarOutputEvent) -> datetime:
    start = event.start
    if start.dateTime:
        dt = datetime.fromisoformat(start.dateTime.replace("Z", "+00:00"))
        # A floating time (no offset, no zone) is a wall time in the world's own zone.
        if dt.tzinfo is None and (world := world_zone()) is not None:
            dt = dt.replace(tzinfo=world)
        if dt.tzinfo is not None:
            return dt.astimezone(UTC).replace(tzinfo=None)
        return dt
    elif start.date:
        return datetime.strptime(start.date, "%Y-%m-%d")
    else:
        return datetime.fromtimestamp(0)


def list_events_sync(request: ListEventsRequest) -> list[EventSummary]:
    try:
        all_events = get_all_events()

        if request.calendar_id:
            wanted = request.calendar_id.strip().lower()
            all_events = [e for e in all_events if (e.calendar_id or "").lower() == wanted]

        if not all_events:
            return []

        events_with_time = [(parse_event_start_time(event), event) for event in all_events]
        events_with_time.sort(key=lambda x: x[0])

        sorted_events = [event for _, event in events_with_time]

        paginated_events = sorted_events[request.offset : request.offset + request.limit]

        event_summaries = []
        for event in paginated_events:
            try:
                summary = EventSummary.model_validate(event.model_dump())
                event_summaries.append(summary)
            except Exception:
                continue

        return event_summaries
    except Exception as e:
        raise Refusal("internal", f"The calendar could not be read ({type(e).__name__}).") from None

"""Reads and writes calendar events as iCalendar (.ics) files."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app_kit import write_bytes
from icalendar import Calendar, Event, vDatetime, vText
from loguru import logger
from models.calendar import (
    CalendarEventAttendee,
    CalendarEventDateTime,
    CalendarEventReminder,
    CalendarEventReminders,
    CalendarOutputEvent,
)
from utils.access import can_use
from utils.path import resolve_calendar_path
from utils.simclock import now as clock_now
from utils.simclock import world_zone

DEFAULT_CALENDAR_FILE = "calendar.ics"


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"timeZone: unknown time zone {name!r}; use an IANA name such as 'America/New_York'") from exc


def _convert_datetime_to_ical(dt: CalendarEventDateTime):
    """The iCalendar value of an event time.

    A time with a `timeZone` is stored in that zone, so it reads back at the wall time given. A time
    with only an offset is stored as that instant in UTC. A time with neither is a wall time in the
    world's zone, stored as UTC, or floating when the world has no zone. All-day events are plain dates.
    """
    if dt.dateTime:
        moment = datetime.fromisoformat(dt.dateTime.replace("Z", "+00:00"))
        if dt.timeZone:
            zone = _zone(dt.timeZone)
            # No offset means a wall time in the zone; an offset means the same instant, shown in the zone.
            moment = moment.replace(tzinfo=zone) if moment.tzinfo is None else moment.astimezone(zone)
        else:
            if moment.tzinfo is None and (world := world_zone()) is not None:
                moment = moment.replace(tzinfo=world)
            if moment.tzinfo is not None:
                moment = moment.astimezone(UTC)
        return vDatetime(moment)
    elif dt.date:
        parsed = datetime.strptime(dt.date, "%Y-%m-%d").date()
        return parsed
    raise ValueError("Either dateTime or date must be provided")


def _convert_ical_to_datetime(ical_dt) -> CalendarEventDateTime:
    if isinstance(ical_dt.dt, datetime):
        return CalendarEventDateTime(
            dateTime=ical_dt.dt.isoformat(),
            date=None,
            timeZone=str(ical_dt.dt.tzinfo) if ical_dt.dt.tzinfo else None,
        )
    else:
        return CalendarEventDateTime(
            dateTime=None,
            date=ical_dt.dt.strftime("%Y-%m-%d"),
            timeZone=None,
        )


def calendar_event_to_ical(event: CalendarOutputEvent) -> Event:
    ical_event = Event()

    ical_event.add("uid", event.id)
    ical_event.add("dtstart", _convert_datetime_to_ical(event.start))
    ical_event.add("dtend", _convert_datetime_to_ical(event.end))
    ical_event.add("dtstamp", datetime.fromisoformat(event.created.replace("Z", "+00:00")))
    ical_event.add("created", datetime.fromisoformat(event.created.replace("Z", "+00:00")))
    ical_event.add("last-modified", datetime.fromisoformat(event.updated.replace("Z", "+00:00")))

    if event.summary:
        ical_event.add("summary", vText(event.summary))

    if event.description:
        ical_event.add("description", vText(event.description))

    if event.location:
        ical_event.add("location", vText(event.location))

    if event.attendees:
        for attendee in event.attendees:
            attendee_str = f"mailto:{attendee.email}"
            params = {}
            if attendee.displayName:
                params["CN"] = attendee.displayName
            if attendee.responseStatus:
                status_map = {
                    "needsAction": "NEEDS-ACTION",
                    "declined": "DECLINED",
                    "tentative": "TENTATIVE",
                    "accepted": "ACCEPTED",
                }
                params["PARTSTAT"] = status_map.get(attendee.responseStatus, "NEEDS-ACTION")
            ical_event.add("attendee", attendee_str, parameters=params)

    if event.colorId:
        ical_event.add("color", event.colorId)

    if event.reminders and event.reminders.overrides:
        for reminder in event.reminders.overrides:
            from icalendar import Alarm

            alarm = Alarm()
            alarm.add("action", "DISPLAY" if reminder.method == "popup" else "EMAIL")
            alarm.add("trigger", timedelta(minutes=-reminder.minutes))
            alarm.add("description", event.summary or "Reminder")
            ical_event.add_component(alarm)

    if event.recurrence:
        _add_recurrence(ical_event, event.recurrence)

    return ical_event


# `recurrence` holds these properties as content lines, as Google Calendar does ("RRULE:FREQ=WEEKLY;COUNT=10").
RECURRENCE_PROPERTIES = ("RRULE", "EXRULE", "RDATE", "EXDATE")


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def recurrence_lines(ical_event: Event) -> list[str] | None:
    """The event's repeat pattern as RFC 5545 content lines, or None when it does not repeat."""
    lines = [
        str(ical_event.content_line(name, value))
        for name in RECURRENCE_PROPERTIES
        for value in _as_list(ical_event.get(name))
    ]
    return lines or None


def _add_recurrence(ical_event: Event, lines: list[str]) -> None:
    """Add recurrence content lines to an event. A bare rule ("FREQ=DAILY") is an RRULE."""
    for line in lines:
        text = line.strip()
        name = text.split(":", 1)[0].split(";", 1)[0].upper()
        if name not in RECURRENCE_PROPERTIES:
            text, name = f"RRULE:{text}", "RRULE"
        parsed = Event.from_ical(f"BEGIN:VEVENT\r\n{text}\r\nEND:VEVENT\r\n")
        value = parsed.get(name)
        if value is None:
            raise ValueError(f"recurrence: cannot read {line!r}")
        ical_event.add(name, value)


def _reminder_minutes(trigger) -> int | None:
    """Minutes before the start for a VALARM trigger such as -PT15M; None for any other kind."""
    offset = getattr(trigger, "dt", None)
    if not isinstance(offset, timedelta) or trigger.params.get("RELATED", "START") != "START":
        return None
    if offset > timedelta(0):
        return None
    return int(-offset.total_seconds() // 60)


def _end_from_duration(dtstart, duration):
    """DTSTART + DURATION as a DTEND-shaped property, so one converter handles both spellings."""
    from icalendar.prop import vDDDTypes

    return vDDDTypes(dtstart.dt + duration.dt)


def ical_event_to_calendar_event(ical_event: Event) -> CalendarOutputEvent:
    """The event model of an iCalendar Event."""
    event_id = str(ical_event.get("uid"))

    dtstart = ical_event.get("dtstart")
    dtend = ical_event.get("dtend")

    # RFC 5545 3.6.1: a VEVENT carries either DTEND or DURATION. Dropping a DURATION event would show its slot as free.
    if not dtstart:
        raise ValueError("Event must have a start time")
    if not dtend:
        duration = ical_event.get("duration")
        if duration is None:
            raise ValueError("Event must have an end time or a duration")
        dtend = _end_from_duration(dtstart, duration)

    start = _convert_ical_to_datetime(dtstart)
    end = _convert_ical_to_datetime(dtend)

    created_dt = ical_event.get("created")
    created = created_dt.dt.isoformat() if created_dt else clock_now().isoformat()

    last_modified_dt = ical_event.get("last-modified")
    updated = last_modified_dt.dt.isoformat() if last_modified_dt else created

    summary = str(ical_event.get("summary")) if ical_event.get("summary") else None
    description = str(ical_event.get("description")) if ical_event.get("description") else None
    location = str(ical_event.get("location")) if ical_event.get("location") else None
    color_id = str(ical_event.get("color")) if ical_event.get("color") else None

    raw_attendees = ical_event.get("attendee", [])
    if not isinstance(raw_attendees, list):
        raw_attendees = [raw_attendees]

    attendees = []
    for att in raw_attendees:
        raw = str(att).strip()
        email = raw[len("mailto:") :] if raw[:7].lower() == "mailto:" else raw
        email = email.strip()
        if not email:
            continue
        params = att.params if hasattr(att, "params") else {}

        display_name = params.get("CN") if params else None

        partstat = params.get("PARTSTAT") if params else None
        status_map: dict[str, Literal["needsAction", "declined", "tentative", "accepted"]] = {
            "NEEDS-ACTION": "needsAction",
            "DECLINED": "declined",
            "TENTATIVE": "tentative",
            "ACCEPTED": "accepted",
        }
        response_status: Literal["needsAction", "declined", "tentative", "accepted"] | None = (
            status_map.get(partstat) if partstat else None
        )

        attendees.append(
            CalendarEventAttendee(
                email=email,
                displayName=display_name,
                responseStatus=response_status,
            )
        )

    reminders = None
    alarms = []
    for component in ical_event.walk():
        if component.name == "VALARM":
            trigger = component.get("trigger")
            action = str(component.get("action", "DISPLAY"))

            minutes = _reminder_minutes(trigger) if trigger else None
            if minutes is not None:
                method = "popup" if action.upper() == "DISPLAY" else "email"
                alarms.append(CalendarEventReminder(method=method, minutes=minutes))

    if alarms:
        reminders = CalendarEventReminders(useDefault=False, overrides=alarms)

    recurrence = recurrence_lines(ical_event)

    return CalendarOutputEvent(
        id=event_id,
        summary=summary,
        description=description,
        start=start,
        end=end,
        location=location,
        attendees=attendees if attendees else None,
        colorId=color_id,
        reminders=reminders,
        recurrence=recurrence,
        created=created,
        updated=updated,
    )


def get_all_ical_files() -> list[Path]:
    calendar_dir = Path(resolve_calendar_path(""))
    if not calendar_dir.exists():
        return []

    return sorted(calendar_dir.rglob("*.ics"))


def visible_ical_files() -> list[Path]:
    return [f for f in get_all_ical_files() if can_use(calendar_id_for(f))]


def calendar_id_for(ical_file: Path) -> str:
    """A calendar's id is its file name without the extension: 'calendar' is the team calendar, '<name>' a person's."""
    return ical_file.stem


def read_calendar_from_file(file_path: Path) -> Calendar:
    with open(file_path, "rb") as f:
        return Calendar.from_ical(f.read())  # type: ignore[return-value, arg-type]


def write_calendar_to_file(calendar: Calendar, file_path: Path) -> None:
    """Write a Calendar object to an iCalendar file, all at once, so no reader sees half a file."""
    write_bytes(file_path, calendar.to_ical())


def find_event_in_calendars(event_id: str) -> tuple[Calendar, Event, Path] | None:
    """The (Calendar, Event, file_path) of the event with this id, or None."""
    for ical_file in visible_ical_files():
        try:
            calendar = read_calendar_from_file(ical_file)
            for component in calendar.walk():
                if component.name == "VEVENT":
                    uid = str(component.get("uid", ""))
                    if uid == event_id:
                        return (calendar, component, ical_file)  # type: ignore[return-value]
        except Exception:
            continue

    return None


def get_all_events() -> list[CalendarOutputEvent]:
    """Every visible event; malformed entries are skipped and logged."""
    events = []
    files = visible_ical_files()
    logger.info(f"visible ical files: {len(files)}")
    for ical_file in files:
        try:
            calendar = read_calendar_from_file(ical_file)
            for component in calendar.walk():
                if component.name == "VEVENT":
                    try:
                        event = ical_event_to_calendar_event(component)  # type: ignore[arg-type]
                        event.calendar_id = calendar_id_for(ical_file)
                        events.append(event)
                    except Exception as exc:
                        logger.warning(f"VEVENT dropped from {ical_file.name} (uid={component.get('uid')!s}): {exc!r}")
                        continue
        except Exception as exc:
            logger.warning(f"calendar file unreadable, skipped: {ical_file}: {exc!r}")
            continue

    return events


def add_event_to_calendar(event: CalendarOutputEvent, calendar_file: str | None = None) -> None:
    """Add an event to a calendar file, DEFAULT_CALENDAR_FILE by default."""
    if calendar_file is None:
        calendar_file = DEFAULT_CALENDAR_FILE
    calendar_id = Path(calendar_file).stem
    if not can_use(calendar_id):
        raise PermissionError(f"you are not a member of calendar {calendar_id!r}")

    calendar_dir = Path(resolve_calendar_path(""))
    calendar_dir.mkdir(parents=True, exist_ok=True)

    file_path = calendar_dir / calendar_file

    if file_path.exists():
        logger.info(f"calendar file exists: {file_path}")
        calendar = read_calendar_from_file(file_path)
    else:
        logger.info(f"calendar file does not exist: {file_path}")
        calendar = Calendar()
        calendar.add("prodid", "-//Coworker Bench Calendar//EN")
        calendar.add("version", "2.0")

    ical_event = calendar_event_to_ical(event)
    calendar.add_component(ical_event)

    write_calendar_to_file(calendar, file_path)


# The stored properties each event field writes. An update rewrites only those of the fields it changed.
_FIELD_PROPERTIES: dict[str, tuple[str, ...]] = {
    "summary": ("SUMMARY",),
    "description": ("DESCRIPTION",),
    "location": ("LOCATION",),
    "start": ("DTSTART", "DTEND", "DURATION"),
    "end": ("DTSTART", "DTEND", "DURATION"),
    "attendees": ("ATTENDEE",),
    "colorId": ("COLOR",),
    "recurrence": RECURRENCE_PROPERTIES,
}


def _as_datetime(value) -> datetime:
    """A DTSTART or EXDATE value as a datetime; an all-day date is midnight of that day."""
    return value if isinstance(value, datetime) else datetime(value.year, value.month, value.day)


# How far into a series an EXDATE is looked for.
_MAX_INSTANCES = 10_000


def _instance_index(rule: str, start, skipped: datetime) -> int | None:
    """Which instance (0, 1, ...) of `rule` from `start` falls at `skipped`, or None if none does."""
    from dateutil.rrule import rrulestr

    for index, instance in enumerate(rrulestr(rule, dtstart=_as_datetime(start))):
        if index >= _MAX_INSTANCES:
            return None
        try:
            if instance == skipped:
                return index
            if instance > skipped:
                return None
        except TypeError:  # a floating time against a zoned one: they never match
            return None
    return None


def _nth_instance(rule: str, start, index: int):
    """Instance number `index` of `rule` from `start`, or None when the series ends first."""
    from itertools import islice

    from dateutil.rrule import rrulestr

    return next(islice(rrulestr(rule, dtstart=_as_datetime(start)), index, None), None)


def _moved_skipped_dates(stored: Event, old_start, new_start) -> list | None:
    """The EXDATE values of a series whose start moved from `old_start` to `new_start`.

    An EXDATE kept as written would match no instance of the moved series, so the skipped instance would
    return. Each moves to the same-numbered instance of the moved series, or is dropped if there is none;
    one that skipped nothing is kept. None when there is no single RRULE or no EXDATE."""
    rules = _as_list(stored.get("RRULE"))
    if len(rules) != 1 or not stored.get("EXDATE"):
        return None
    rule = rules[0].to_ical().decode()
    kept: list = []
    for prop in _as_list(stored.get("EXDATE")):
        for item in prop.dts:
            index = _instance_index(rule, old_start, _as_datetime(item.dt))
            if index is None:
                kept.append(item.dt)
            elif (moved := _nth_instance(rule, new_start, index)) is not None:
                kept.append(moved if isinstance(new_start, datetime) else moved.date())
    return kept


def update_event_in_calendar(event: CalendarOutputEvent, changed: set[str]) -> bool:
    """Write only the fields named in `changed` onto the stored event; False if it is not found.

    The stored event holds more than the model does (exception dates, organizer, status, alarms, X- properties),
    so rebuilding it from the model would, for example, end a series when its meeting is renamed.
    """
    result = find_event_in_calendars(event.id)
    if not result:
        return False

    calendar, stored, file_path = result
    rebuilt = calendar_event_to_ical(event)
    skipped = None
    if "start" in changed and "recurrence" not in changed:
        old_start, new_start = stored.get("DTSTART").dt, rebuilt.get("DTSTART").dt
        if old_start != new_start:
            try:
                skipped = _moved_skipped_dates(stored, old_start, new_start)
            except (ValueError, TypeError) as exc:  # a rule dateutil cannot expand: leave them
                logger.warning(f"EXDATE of {event.id} not moved with the series: {exc!r}")

    for name in {p for field in changed for p in _FIELD_PROPERTIES.get(field, ())}:
        stored.pop(name, None)
        for value in _as_list(rebuilt.get(name)):
            stored.add(name, value)
    if skipped is not None:
        stored.pop("EXDATE", None)
        for value in skipped:
            stored.add("exdate", value)
    if "reminders" in changed:
        stored.subcomponents = [c for c in stored.subcomponents if c.name != "VALARM"]
        stored.subcomponents += [c for c in rebuilt.subcomponents if c.name == "VALARM"]
    stored.pop("LAST-MODIFIED", None)
    stored.add("last-modified", rebuilt.get("last-modified").dt)

    write_calendar_to_file(calendar, file_path)

    return True


def delete_event_from_calendar(event_id: str) -> bool:
    """Delete an event from its calendar file; False if it is not found."""
    result = find_event_in_calendars(event_id)
    if not result:
        return False

    calendar, event, file_path = result

    calendar.subcomponents.remove(event)

    write_calendar_to_file(calendar, file_path)

    return True

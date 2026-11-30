"""The calendar app, for the conformance cases: a team calendar with one event, and what the app does not do
yet.
"""

from __future__ import annotations

from pathlib import Path

from harness import ToolSpec

SEED = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:sync-1
SUMMARY:Weekly sync
DTSTART:20250310T100000Z
DTEND:20250310T110000Z
DTSTAMP:20250301T090000Z
CREATED:20250301T090000Z
END:VEVENT
END:VCALENDAR
"""


class CalendarAdapter:
    app = "calendar"
    soft_delete = False
    stamped = True

    def env(self, root: Path) -> dict[str, str]:
        return {"APP_CALENDAR_DATA_ROOT": str(root)}

    def seed(self, root: Path) -> None:
        (root / "calendar.ics").write_text(SEED)

    def stored_text(self, root: Path, space: str) -> str:
        return "".join(p.read_text(encoding="utf-8") for p in sorted(root.glob("*.ics")))

    def break_writes(self, monkeypatch) -> None:
        import utils.ical

        def failing(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(utils.ical, "add_event_to_calendar", failing)
        monkeypatch.setattr("tools.create_event.add_event_to_calendar", failing)
        monkeypatch.setattr("tools.update_event.update_event_in_calendar", failing)
        monkeypatch.setattr("tools.delete_event.delete_event_from_calendar", failing)

    def reads_as_deleted(self, h, deleted: dict) -> bool:
        """A delete is hard: the event then reads as not found."""
        answer = h.call("calendar", {"request": {"action": "read", "event_id": deleted["request"]["event_id"]}})
        return answer.is_error and (answer.structured or {}).get("error", {}).get("code") == "not_found"

    def tools(self) -> list[ToolSpec]:
        return TOOLS


def _create(space: str) -> dict:
    return {
        "request": {
            "action": "create",
            "summary": "Planning",
            "start_datetime": "2031-03-10T09:00:00-05:00",
            "end_datetime": "2031-03-10T10:00:00-05:00",
        }
    }


# What the tool does not do yet, by case, and the change that makes it do it.
GHOST = "the calendar app has no list of the cast, so a stamp from outside it is served like any other caller and its write is not refused"
STALE = "no expected_version yet; it comes with explicit patches"


def _update(space: str) -> dict:
    return {"request": {"action": "update", "event_id": "sync-1", "summary": "Planning"}}


def _delete(space: str) -> dict:
    return {"request": {"action": "delete", "event_id": "sync-1"}}


TOOLS = [
    ToolSpec(
        "calendar", "create", valid=_create, text_fields=["request.summary"], known_gaps={"C6b": GHOST, "C16": GHOST}
    ),
    ToolSpec(
        "calendar",
        "update",
        valid=_update,
        label="calendar_update",
        id_field="request.event_id",
        text_fields=["request.summary"],
        patch_fields=["request.summary"],
        known_gaps={"C6b": GHOST, "C9c": STALE, "C16": GHOST},
    ),
    ToolSpec(
        "calendar",
        "delete",
        valid=_delete,
        label="calendar_delete",
        id_field="request.event_id",
        known_gaps={"C6b": GHOST, "C16": GHOST},
    ),
    ToolSpec("calendar_schema", "read", valid=lambda s: {"request": {"model": "input"}}, known_gaps={"C6b": GHOST}),
]

ADAPTER = CalendarAdapter()

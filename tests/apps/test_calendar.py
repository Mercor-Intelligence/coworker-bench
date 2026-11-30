"""Calendar under concurrent callers, and what an update keeps."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

pytest.importorskip("fastmcp")
CALENDAR = Path(__file__).resolve().parents[2] / "src" / "coworker_bench" / "environment" / "apps" / "calendar"
sys.path.insert(0, str(CALENDAR))
# Calendar reads its data folder once, at import, so every test shares one folder and resets it.
ROOT = Path(tempfile.mkdtemp(prefix="calendar-test-"))
os.environ["APP_CALENDAR_DATA_ROOT"] = str(ROOT)
os.environ["COORDINATOR_ROOT"] = str(ROOT / "no-coordinator")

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
ATTENDEE;CN=Ana Diaz;PARTSTAT=ACCEPTED:mailto:ana@x.com
ATTENDEE;PARTSTAT=DECLINED:mailto:ben@x.com
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture
def data():
    shutil.rmtree(ROOT, ignore_errors=True)
    ROOT.mkdir()
    return ROOT


def answer(result) -> dict:
    """A call's envelope, flattened: `ok`, the refusal's message as `error` (None when it took effect), and the
    answer's own fields.
    """
    envelope = result.structured_content
    return {"ok": envelope["ok"], "error": (envelope["error"] or {}).get("message"), **(envelope["data"] or {})}


def call(**kwargs) -> dict:
    from tools._meta_tools import CalendarInput, calendar

    return answer(asyncio.run(calendar(CalendarInput(**kwargs))))


def read(event_id: str) -> dict:
    return call(action="read", event_id=event_id)["read"]["event"]


def test_events_created_at_the_same_moment_are_all_stored(data, monkeypatch):
    """Events created at the same moment must all be stored. Of 30 creates that all report success, all 30 must
    be saved.
    """
    from tools._meta_tools import CalendarInput, calendar
    from utils import ical

    real_read = ical.read_calendar_from_file

    def slow_read(path):
        time.sleep(0.01)  # widen the read-then-write window so overlapping calls always clash
        return real_read(path)

    monkeypatch.setattr(ical, "read_calendar_from_file", slow_read)

    async def run():
        calls = []
        for i in range(30):
            calls.append(
                calendar(
                    CalendarInput(
                        action="create",
                        summary=f"m{i}",
                        start_datetime="2025-03-10T09:00:00Z",
                        end_datetime="2025-03-10T09:30:00Z",
                    )
                )
            )
            if i % 5 == 0:
                calls.append(calendar(CalendarInput(action="list", limit=100)))
        return [answer(r) for r in await asyncio.gather(*calls)]

    results = asyncio.run(run())
    assert all(r["ok"] for r in results)
    events = call(action="list", limit=100)["list"]["events"]
    assert sorted(e["summary"] for e in events) == sorted(f"m{i}" for i in range(30))


def test_a_failed_save_leaves_the_calendar_whole(data, monkeypatch):
    from utils import ical

    (data / "calendar.ics").write_text(SEED)

    def broken_to_ical(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ical.Calendar, "to_ical", broken_to_ical)
    result = call(
        action="create", summary="new", start_datetime="2025-03-11T09:00:00Z", end_datetime="2025-03-11T10:00:00Z"
    )
    assert result["ok"] is False
    monkeypatch.undo()
    assert (data / "calendar.ics").read_text() == SEED
    assert [p.name for p in data.iterdir()] == ["calendar.ics"]


def test_editing_the_attendee_list_keeps_existing_replies(data):
    (data / "calendar.ics").write_text(SEED)
    result = call(action="update", event_id="sync-1", attendees=["ana@x.com", "cy@x.com"])
    assert result["ok"] is True
    attendees = read("sync-1")["attendees"]
    assert attendees == [
        {"email": "ana@x.com", "displayName": "Ana Diaz", "responseStatus": "accepted"},
        {"email": "cy@x.com", "displayName": None, "responseStatus": None},
    ]


def test_an_update_that_leaves_attendees_alone_keeps_them(data):
    (data / "calendar.ics").write_text(SEED)
    call(action="update", event_id="sync-1", summary="Weekly sync (moved)")
    assert [a["responseStatus"] for a in read("sync-1")["attendees"]] == ["accepted", "declined"]


def set_virtual_clock(when: str, time_zone: str | None = None) -> None:
    clock = ROOT / "no-coordinator" / "checkpoint_observations" / "clock.json"
    clock.parent.mkdir(parents=True, exist_ok=True)
    state = {"mode": "virtual", "virtual_now": when}
    if time_zone is not None:
        state["time_zone"] = time_zone
    clock.write_text(json.dumps(state))


@pytest.mark.parametrize(
    ("time_zone", "stored"),
    [
        ("America/New_York", "2025-03-12T13:00:00+00:00"),  # 09:00 EDT, after the change
        (None, "2025-03-12T14:00:00+00:00"),  # the clock's fixed -05:00: unchanged
        ("Mars/Olympus_Mons", "2025-03-12T14:00:00+00:00"),  # a name that is no zone: the offset
    ],
)
def test_a_zoneless_time_across_a_dst_change_is_read_in_the_worlds_named_zone(data, time_zone, stored):
    """A zoneless time must be read in the world's named zone, not the clock's fixed offset. On a world clocked
    at -05:00 before the US change to daylight time, a zoneless 09:00 after it must be stored as 13:00Z,
    which is 09:00 local.
    """
    set_virtual_clock("2025-03-07T09:00:00-05:00", time_zone)
    event_id = call(
        action="create",
        summary="after the change",
        start_datetime="2025-03-12T09:00:00",
        end_datetime="2025-03-12T10:00:00",
    )["id"]
    assert read(event_id)["start"]["dateTime"] == stored


def test_created_and_updated_follow_the_worlds_virtual_clock(data):
    """`created` and `updated` must follow the world's virtual clock, so they compare with the times on mail
    and chat.
    """
    set_virtual_clock("2025-03-10T09:00:00-05:00")
    event_id = call(
        action="create", summary="Plan", start_datetime="2025-03-12T09:00:00Z", end_datetime="2025-03-12T10:00:00Z"
    )["id"]
    assert read(event_id)["created"] == "2025-03-10T14:00:00+00:00"

    set_virtual_clock("2025-03-10T11:30:00-05:00")
    call(action="update", event_id=event_id, summary="Plan v2")
    event = read(event_id)
    assert (event["created"], event["updated"]) == ("2025-03-10T14:00:00+00:00", "2025-03-10T16:30:00+00:00")
    assert "CREATED:20250310T140000Z" in (data / "calendar.ics").read_text()


def test_moving_only_the_start_past_the_end_is_refused(data):
    (data / "calendar.ics").write_text(SEED)
    result = call(action="update", event_id="sync-1", start_datetime="2025-03-10T15:00:00Z")
    assert result["ok"] is False
    assert "ends before it starts" in result["error"]
    assert read("sync-1")["start"]["dateTime"] == "2025-03-10T10:00:00+00:00"


def test_moving_both_ends_together_still_works(data):
    (data / "calendar.ics").write_text(SEED)
    result = call(
        action="update",
        event_id="sync-1",
        start_datetime="2025-03-10T15:00:00",
        end_datetime="2025-03-10T16:00:00",
        timezone="America/New_York",
    )
    assert result["ok"] is True


def test_creating_an_event_that_ends_before_it_starts_is_refused(data):
    result = call(
        action="create",
        summary="Backwards",
        start_datetime="2025-03-10T10:00:00-05:00",
        end_datetime="2025-03-10T09:00:00-05:00",
    )
    assert result["ok"] is False
    assert not (data / "calendar.ics").exists()


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ({"start_date": "2025-03-10"}, {"end_date": "2025-03-10"}),  # zero-length all-day
        ({"start_datetime": "2025-03-10T10:00:00Z"}, {"end_datetime": "2025-03-10T06:00:00-05:00"}),  # 11:00 UTC
    ],
)
def test_events_that_do_not_end_before_they_start_are_kept(data, start, end):
    assert call(action="create", summary="ok", **start, **end)["ok"] is True


def test_an_event_in_a_named_zone_sorts_and_reads_in_that_zone(data):
    """An event must keep its `timeZone`, so 10:00 New York lists after the 14:00 UTC review it follows, not as
    10:00 UTC.
    """
    from models.calendar import CreateEventRequest
    from tools.create_event import create_event_sync

    def make(summary, start, end):
        return create_event_sync(CreateEventRequest(summary=summary, start=start, end=end))

    ny = make(
        "ny standup",
        {"dateTime": "2025-01-06T10:00:00", "timeZone": "America/New_York"},
        {"dateTime": "2025-01-06T10:30:00", "timeZone": "America/New_York"},
    )
    make("utc review", {"dateTime": "2025-01-06T14:00:00Z"}, {"dateTime": "2025-01-06T14:30:00Z"})
    events = call(action="list", limit=100)["list"]["events"]
    assert [e["summary"] for e in events] == ["utc review", "ny standup"]
    # the agent reads back the wall time it asked for, with the zone and the right offset
    assert read(ny)["start"] == {"dateTime": "2025-01-06T10:00:00-05:00", "date": None, "timeZone": "America/New_York"}
    assert "DTSTART;TZID=America/New_York:20250106T100000" in (data / "calendar.ics").read_text()


def test_the_calendar_tools_timezone_applies_to_both_ends(data):
    event_id = call(
        action="create",
        summary="Lunch",
        start_datetime="2025-07-01T12:00:00",
        end_datetime="2025-07-01T13:00:00",
        timezone="Europe/London",
    )["id"]
    event = read(event_id)
    assert (event["start"]["dateTime"], event["end"]["dateTime"]) == (
        "2025-07-01T12:00:00+01:00",
        "2025-07-01T13:00:00+01:00",
    )
    assert event["start"]["timeZone"] == event["end"]["timeZone"] == "Europe/London"


def test_an_offset_time_keeps_its_instant(data):
    call(
        action="create",
        summary="offset call",
        start_datetime="2025-01-06T10:00:00-05:00",
        end_datetime="2025-01-06T11:00:00-05:00",
    )
    call(
        action="create",
        summary="utc review",
        start_datetime="2025-01-06T14:00:00Z",
        end_datetime="2025-01-06T14:30:00Z",
    )
    events = call(action="list", limit=100)["list"]["events"]
    assert [e["summary"] for e in events] == ["utc review", "offset call"]
    assert events[1]["start"]["dateTime"] == "2025-01-06T15:00:00+00:00"


def test_moving_one_end_keeps_the_events_zone(data):
    event_id = call(
        action="create",
        summary="Review",
        start_datetime="2025-01-06T10:00:00",
        end_datetime="2025-01-06T11:00:00",
        timezone="Asia/Tokyo",
    )["id"]
    result = call(action="update", event_id=event_id, end_datetime="2025-01-06T11:30:00", timezone="Asia/Tokyo")
    assert result["ok"] is True
    event = read(event_id)
    assert event["start"] == {"dateTime": "2025-01-06T10:00:00+09:00", "date": None, "timeZone": "Asia/Tokyo"}
    assert event["end"]["dateTime"] == "2025-01-06T11:30:00+09:00"


def test_moving_one_end_without_a_zone_keeps_the_events_zone(data):
    """An update that gives only a new end time, with no zone, must keep the end's zone. The end must sort in
    its own zone, and the check that an event does not end before it starts must still run.
    """
    event_id = call(
        action="create",
        summary="Review",
        start_datetime="2025-01-06T10:00:00",
        end_datetime="2025-01-06T11:00:00",
        timezone="Asia/Tokyo",
    )["id"]
    result = call(action="update", event_id=event_id, end_datetime="2025-01-06T11:30:00")
    assert result["ok"] is True
    assert read(event_id)["end"] == {"dateTime": "2025-01-06T11:30:00+09:00", "date": None, "timeZone": "Asia/Tokyo"}
    refused = call(action="update", event_id=event_id, end_datetime="2025-01-06T09:00:00")
    assert refused["ok"] is False
    assert "ends before it starts" in refused["error"]


def test_an_unknown_zone_is_refused(data):
    result = call(
        action="create",
        summary="Somewhere",
        start_datetime="2025-01-06T10:00:00",
        end_datetime="2025-01-06T11:00:00",
        timezone="Mars/Olympus_Mons",
    )
    assert result["ok"] is False
    assert "unknown time zone" in result["error"]
    assert not (data / "calendar.ics").exists()


def test_utc_and_zoneless_times_are_stored_as_before(data):
    utc = call(
        action="create", summary="u", start_datetime="2025-01-06T09:00:00Z", end_datetime="2025-01-06T10:00:00Z"
    )["id"]
    floating = call(
        action="create", summary="f", start_datetime="2025-01-06T09:00:00", end_datetime="2025-01-06T10:00:00"
    )["id"]
    lines = (data / "calendar.ics").read_text().splitlines()
    assert "DTSTART:20250106T090000Z" in lines and "DTSTART:20250106T090000" in lines
    assert read(utc)["start"] == {"dateTime": "2025-01-06T09:00:00+00:00", "date": None, "timeZone": "UTC"}
    assert read(floating)["start"] == {"dateTime": "2025-01-06T09:00:00", "date": None, "timeZone": None}


def as_caller(actor_id, **kwargs) -> dict:
    from app_kit.caller import calling_as

    with calling_as(actor_id):
        return call(**kwargs)


def limit_team_calendar(data):
    """The team calendar is limited to Ana and the agent."""
    (data / "calendar.ics").write_text(SEED)
    (data / "jordan.ics").write_text(
        SEED.replace("UID:sync-1", "UID:jordan-1").replace("SUMMARY:Weekly sync", "SUMMARY:Jordan 1:1")
    )
    (data / "members.json").write_text(
        json.dumps({"calendar": ["target_agent", "ana_vca"], "jordan": ["target_agent", "ana_vca", "bob_vca"]})
    )


def test_a_calendar_limited_to_its_members_is_hidden_from_everyone_else(data):
    """A calendar space's `members` must limit who can read and write it. Everyone else must not see it."""
    limit_team_calendar(data)
    listed = as_caller("bob_vca", action="list", limit=100)["list"]["events"]
    assert [e["summary"] for e in listed] == ["Jordan 1:1"]
    assert "not found" in as_caller("bob_vca", action="read", event_id="sync-1")["error"]
    update = as_caller("bob_vca", action="update", event_id="sync-1", summary="hijacked")
    assert update["ok"] is False
    delete = as_caller("bob_vca", action="delete", event_id="sync-1")
    assert delete["ok"] is False
    create = as_caller(
        "bob_vca",
        action="create",
        summary="x",
        start_datetime="2025-03-11T09:00:00Z",
        end_datetime="2025-03-11T10:00:00Z",
    )
    assert create["ok"] is False and "not a member of calendar 'calendar'" in create["error"]
    assert "hijacked" not in (data / "calendar.ics").read_text()


def test_a_coworker_cannot_list_a_calendar_without_a_matching_member_rule(data):
    (data / "calendar.ics").write_text(SEED)
    (data / "members.json").write_text(json.dumps({"team_calendar": ["target_agent", "ana_vca"]}))
    assert as_caller("bob_vca", action="list", limit=100)["list"]["events"] == []


@pytest.mark.parametrize("caller", ["target_agent", "ana_vca", "coordinator", "coordinator__facilities", None])
def test_members_and_the_workplace_use_a_limited_calendar(data, caller):
    limit_team_calendar(data)
    listed = as_caller(caller, action="list", limit=100)["list"]["events"]
    assert sorted(e["summary"] for e in listed) == ["Jordan 1:1", "Weekly sync"]
    assert as_caller(caller, action="update", event_id="sync-1", summary="moved")["ok"]


def test_a_time_with_no_zone_is_the_worlds_local_time(data):
    """A time with no offset and no zone must be read as the world's local time, so 9:00 in a world on New York
    time lists after an 11:00 UTC (6:00 New York) call.
    """
    set_virtual_clock("2027-03-09T08:00:00-05:00")
    nine = call(
        action="create", summary="nine local", start_datetime="2027-03-09T09:00:00", end_datetime="2027-03-09T10:00:00"
    )["id"]
    call(
        action="create", summary="six local", start_datetime="2027-03-09T11:00:00Z", end_datetime="2027-03-09T11:30:00Z"
    )
    events = call(action="list", limit=100)["list"]["events"]
    assert [e["summary"] for e in events] == ["six local", "nine local"]
    assert read(nine)["start"]["dateTime"] == "2027-03-09T14:00:00+00:00"


def test_a_seeded_floating_time_sorts_in_the_worlds_zone(data):
    (data / "calendar.ics").write_text(
        SEED.replace(
            "DTSTART:20250310T100000Z\nDTEND:20250310T110000Z", "DTSTART:20250310T100000\nDTEND:20250310T110000"
        )
    )
    set_virtual_clock("2025-03-10T08:00:00-05:00")
    call(
        action="create", summary="early utc", start_datetime="2025-03-10T13:00:00Z", end_datetime="2025-03-10T13:30:00Z"
    )  # 8:00 New York, before 10:00 local
    events = call(action="list", limit=100)["list"]["events"]
    assert [e["summary"] for e in events] == ["early utc", "Weekly sync"]


def test_a_wall_time_update_of_a_zoneless_event_stays_local(data):
    """A wall-time update of a zoneless event must stay local. It must not be read as UTC, which would move the
    event by the world's offset.
    """
    set_virtual_clock("2027-03-09T08:00:00-05:00")
    event_id = call(
        action="create", summary="sync", start_datetime="2027-03-09T09:00:00", end_datetime="2027-03-09T10:00:00"
    )["id"]
    moved = call(
        action="update", event_id=event_id, start_datetime="2027-03-09T09:30:00", end_datetime="2027-03-09T10:30:00"
    )
    assert moved["ok"] is True
    assert read(event_id)["start"]["dateTime"] == "2027-03-09T14:30:00+00:00"  # 9:30 New York
    # Only the end, as a wall time: 9:45 local is after the 9:30 start, not 9:45 UTC before it.
    shortened = call(action="update", event_id=event_id, end_datetime="2027-03-09T09:45:00")
    assert shortened["ok"] is True, shortened
    assert read(event_id)["end"]["dateTime"] == "2027-03-09T14:45:00+00:00"


def test_a_timezone_only_update_of_a_zoneless_event_keeps_its_local_wall_times(data):
    """A timezone-only update of a zoneless event must keep its local wall times: 09:00 New York must become
    09:00 London, not 14:00 London.
    """
    set_virtual_clock("2027-03-09T08:00:00-05:00")
    event_id = call(
        action="create", summary="sync", start_datetime="2027-03-09T09:00:00", end_datetime="2027-03-09T10:00:00"
    )["id"]
    result = call(action="update", event_id=event_id, timezone="Europe/London")
    assert result["ok"] is True, result
    event = read(event_id)
    assert event["start"] == {"dateTime": "2027-03-09T09:00:00+00:00", "date": None, "timeZone": "Europe/London"}
    assert event["end"]["dateTime"] == "2027-03-09T10:00:00+00:00"


def test_a_local_start_after_a_utc_end_is_refused(data):
    """A time with no zone must be compared with a time that has one: 10:00 local (15:00 UTC) to 14:30 UTC must
    be refused as ending before it starts.
    """
    set_virtual_clock("2027-03-09T08:00:00-05:00")
    made = call(
        action="create", summary="backwards", start_datetime="2027-03-09T10:00:00", end_datetime="2027-03-09T14:30:00Z"
    )
    assert made["ok"] is False and "ends before it starts" in made["error"]


def test_an_empty_attendee_list_clears_the_attendees(data):
    (data / "calendar.ics").write_text(SEED)
    result = call(action="update", event_id="sync-1", attendees=[])
    assert result["ok"] is True
    assert read("sync-1")["attendees"] is None
    assert "ATTENDEE" not in (data / "calendar.ics").read_text()


def test_a_timezone_alone_moves_the_wall_times_into_that_zone(data):
    """A timezone with no new start or end must still be applied, moving the wall times into that zone."""
    event_id = call(
        action="create",
        summary="Review",
        start_datetime="2025-01-06T10:00:00",
        end_datetime="2025-01-06T11:00:00",
        timezone="Asia/Tokyo",
    )["id"]
    result = call(action="update", event_id=event_id, timezone="Europe/London")
    assert result["ok"] is True
    event = read(event_id)
    assert event["start"] == {"dateTime": "2025-01-06T10:00:00+00:00", "date": None, "timeZone": "Europe/London"}
    assert event["end"]["dateTime"] == "2025-01-06T11:00:00+00:00"


def test_a_timezone_alone_on_an_all_day_event_is_refused(data):
    event_id = call(action="create", summary="Offsite", start_date="2025-01-06", end_date="2025-01-07")["id"]
    result = call(action="update", event_id=event_id, timezone="Europe/London")
    assert result["ok"] is False
    assert "all-day" in result["error"]
    unknown = call(action="update", event_id=event_id, timezone="Mars/Olympus_Mons")
    assert unknown["ok"] is False


def test_a_new_event_id_carries_the_worlds_date(data):
    """A new event id must carry the world's date, so a world on 2027-03-09 hands the agent an id with that
    date, not today's real date.
    """
    set_virtual_clock("2027-03-09T09:00:00-05:00")
    made = call(
        action="create",
        summary="Review",
        start_datetime="2027-03-09T15:00:00-05:00",
        end_datetime="2027-03-09T16:00:00-05:00",
    )
    assert made["id"].startswith("20270309_140000_"), made["id"]


def test_a_timezone_alone_reads_and_writes_in_one_step(data, monkeypatch):
    """A timezone-only update must read the old times and write the new ones in one step, so a move made in
    between is not overwritten.
    """
    from tools._meta_tools import CalendarInput, calendar
    from utils import ical

    event_id = call(
        action="create",
        summary="Review",
        start_datetime="2025-01-06T10:00:00",
        end_datetime="2025-01-06T11:00:00",
        timezone="Asia/Tokyo",
    )["id"]
    real_read = ical.read_calendar_from_file

    def slow_read(path):
        time.sleep(0.05)  # hold each call long enough for the other one to queue behind it
        return real_read(path)

    monkeypatch.setattr(ical, "read_calendar_from_file", slow_read)

    async def run():
        rezone = asyncio.ensure_future(
            calendar(CalendarInput(action="update", event_id=event_id, timezone="Europe/London"))
        )
        await asyncio.sleep(0.01)  # the re-zone holds the calendar; the move waits for it
        move = calendar(
            CalendarInput(
                action="update",
                event_id=event_id,
                start_datetime="2025-01-06T15:00:00",
                end_datetime="2025-01-06T16:00:00",
            )
        )
        return await asyncio.gather(rezone, move)

    for result in asyncio.run(run()):
        assert answer(result)["ok"] is True
    monkeypatch.undo()
    assert read(event_id)["start"] == {
        "dateTime": "2025-01-06T15:00:00+00:00",
        "date": None,
        "timeZone": "Europe/London",
    }


SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:rec-1
SUMMARY:Weekly sync
DTSTART;TZID=America/New_York:20250310T100000
DTEND;TZID=America/New_York:20250310T110000
DTSTAMP:20250301T090000Z
CREATED:20250301T090000Z
RRULE:FREQ=WEEKLY;COUNT=10
EXDATE;TZID=America/New_York:20250317T100000
ORGANIZER;CN=Ana:mailto:ana@x.com
STATUS:CONFIRMED
X-TEAM-NOTE:keep me
ATTENDEE;CN=Ana Diaz;PARTSTAT=ACCEPTED:mailto:ana@x.com
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-PT15M
DESCRIPTION:r
END:VALARM
END:VEVENT
END:VCALENDAR
"""


def test_read_shows_how_a_seeded_event_repeats_and_its_reminder(data):
    """A read must show how a seeded event repeats, its skipped date and its 15-minute reminder, not a Python
    repr or null.
    """
    (data / "calendar.ics").write_text(SERIES)
    event = read("rec-1")
    assert event["recurrence"] == ["RRULE:FREQ=WEEKLY;COUNT=10", "EXDATE;TZID=America/New_York:20250317T100000"]
    assert event["reminders"] == {"useDefault": False, "overrides": [{"method": "popup", "minutes": 15}]}


def test_list_shows_how_an_event_repeats(data):
    (data / "calendar.ics").write_text(SERIES)
    call(action="create", summary="one-off", start_datetime="2025-03-11T09:00:00Z", end_datetime="2025-03-11T10:00:00Z")
    events = {e["summary"]: e for e in call(action="list", limit=100)["list"]["events"]}
    assert events["Weekly sync"]["recurrence"][0] == "RRULE:FREQ=WEEKLY;COUNT=10"
    assert events["one-off"]["recurrence"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"summary": "Weekly sync v2"},
        {"start_datetime": "2025-03-10T10:30:00", "end_datetime": "2025-03-10T11:30:00"},
        {"attendees": ["ana@x.com", "cy@x.com"]},
    ],
)
def test_an_update_keeps_what_it_did_not_change(data, change):
    """An update must keep what it did not change: the series, the skipped date, the organizer, the status, the
    X- property and the reminder.
    """
    (data / "calendar.ics").write_text(SERIES)
    assert call(action="update", event_id="rec-1", **change)["ok"] is True
    text = (data / "calendar.ics").read_text()
    # A moved series keeps its skipped week, moved with it (see the test below).
    skipped = (
        "EXDATE;TZID=America/New_York:20250317T103000"
        if "start_datetime" in change
        else "EXDATE;TZID=America/New_York:20250317T100000"
    )
    for line in (
        "RRULE:FREQ=WEEKLY;COUNT=10",
        skipped,
        "ORGANIZER;CN=Ana:mailto:ana@x.com",
        "STATUS:CONFIRMED",
        "X-TEAM-NOTE:keep me",
        "TRIGGER:-PT15M",
        "DTSTAMP:20250301T090000Z",
    ):
        assert line in text, (line, text)
    event = read("rec-1")
    assert event["recurrence"][0] == "RRULE:FREQ=WEEKLY;COUNT=10"
    assert event["reminders"]["overrides"] == [{"method": "popup", "minutes": 15}]


def _occurrences(event_id):
    from dateutil.rrule import rrulestr
    from utils.ical import find_event_in_calendars

    _, stored, _ = find_event_in_calendars(event_id)
    start = stored.get("DTSTART").dt
    rule = rrulestr(stored.get("RRULE").to_ical().decode(), dtstart=start)
    skipped = {
        d.dt
        for e in (
            stored.get("EXDATE")
            if isinstance(stored.get("EXDATE"), list)
            else [stored.get("EXDATE")]
            if stored.get("EXDATE")
            else []
        )
        for d in e.dts
    }
    return [o for o in rule if o not in skipped]


@pytest.mark.parametrize(
    "move",
    [
        {"start_datetime": "2025-03-10T10:30:00", "end_datetime": "2025-03-10T11:30:00"},  # later the same day
        {"start_datetime": "2025-03-11T10:00:00", "end_datetime": "2025-03-11T11:00:00"},  # a day later
    ],
)
def test_moving_a_series_moves_its_skipped_dates(data, move):
    (data / "calendar.ics").write_text(SERIES)
    before = _occurrences("rec-1")
    assert len(before) == 9
    assert call(action="update", event_id="rec-1", **move)["ok"] is True
    after = _occurrences("rec-1")
    assert len(after) == 9, after
    from datetime import datetime
    from zoneinfo import ZoneInfo

    new_start = datetime.fromisoformat(move["start_datetime"]).replace(tzinfo=ZoneInfo("America/New_York"))
    shift = new_start - before[0]
    assert [a - shift for a in after] == before


def test_a_skipped_date_the_moved_series_no_longer_reaches_is_dropped(data):
    """The skipped date moves to the moved series' instance in the same place; when the moved series has no
    such instance (it ends first), the EXDATE is dropped rather than left matching nothing.
    """
    series = SERIES.replace("RRULE:FREQ=WEEKLY;COUNT=10", "RRULE:FREQ=WEEKLY;UNTIL=20250325T150000Z")
    (data / "calendar.ics").write_text(series)
    # Two weeks later the series has one instance (03-24), so the skipped second one has nowhere to go.
    assert (
        call(
            action="update", event_id="rec-1", start_datetime="2025-03-24T10:00:00", end_datetime="2025-03-24T11:00:00"
        )["ok"]
        is True
    )
    assert "EXDATE" not in (data / "calendar.ics").read_text()


def test_an_update_changes_what_it_names(data):
    (data / "calendar.ics").write_text(SERIES)
    call(
        action="update",
        event_id="rec-1",
        summary="Weekly sync v2",
        start_datetime="2025-03-10T10:30:00",
        end_datetime="2025-03-10T11:30:00",
    )
    event = read("rec-1")
    assert event["summary"] == "Weekly sync v2"
    assert event["start"] == {"dateTime": "2025-03-10T10:30:00-04:00", "date": None, "timeZone": "America/New_York"}
    text = (data / "calendar.ics").read_text()
    assert text.count("SUMMARY:") == 1 and text.count("DTSTART") == 1


def test_a_new_event_stores_its_recurrence_rule_as_given(data):
    """A new event must store the documented form 'RRULE:FREQ=WEEKLY;COUNT=3' as given, not as
    'RRULE:COUNT=3;RRULE:FREQ=WEEKLY'.
    """
    from models.calendar import CreateEventRequest
    from tools.create_event import create_event_sync

    made = create_event_sync(
        CreateEventRequest(
            summary="standup",
            start={"dateTime": "2025-03-10T09:00:00Z"},
            end={"dateTime": "2025-03-10T09:15:00Z"},
            recurrence=["RRULE:FREQ=WEEKLY;COUNT=3"],
        )
    )
    assert "RRULE:FREQ=WEEKLY;COUNT=3" in (data / "calendar.ics").read_text().splitlines()
    assert read(made)["recurrence"] == ["RRULE:FREQ=WEEKLY;COUNT=3"]


def test_a_refusal_is_the_envelope_with_its_code_and_message(data):
    from tools._meta_tools import CalendarInput, calendar

    missing = asyncio.run(calendar(CalendarInput(action="read", event_id="nope")))
    assert missing.is_error and missing.structured_content == {
        "ok": False,
        "data": None,
        "error": {"code": "not_found", "message": "Event not found with ID: nope", "field": "event_id"},
    }
    assert missing.content[0].text == "Error (not_found): Event not found with ID: nope"
    gone = call(action="delete", event_id="nope")
    assert gone["ok"] is False and gone["error"] == "Event not found with ID: nope"
    assert call(action="create")["error"] == "Required: summary"


def test_a_write_answers_the_event_id_and_that_it_changed(data):
    made = call(
        action="create", summary="x", start_datetime="2025-03-11T09:00:00Z", end_datetime="2025-03-11T10:00:00Z"
    )
    assert made["ok"] and made["action"] == "create" and made["changed"] is True and made["id"]
    assert read(made["id"])["summary"] == "x"


@pytest.mark.parametrize(
    "change",
    [
        {"start_date": "2025-03-11"},
        {"end_date": "2025-03-11"},
    ],
    ids=["all-day-start", "all-day-end"],
)
def test_a_date_on_one_end_of_a_timed_event_is_refused(data, change):
    """Moving one end of a timed event to a date (or the reverse) is refused: a calendar file cannot hold a
    date at one end and a time at the other, and the two cannot be put in order.
    """
    (data / "calendar.ics").write_text(SEED)
    before = (data / "calendar.ics").read_text()
    result = call(action="update", event_id="sync-1", **change)
    assert result["ok"] is False and "both be dates" in result["error"], result
    assert (data / "calendar.ics").read_text() == before


def test_an_update_to_what_is_there_changes_nothing(data):
    """An update that sets a field to the value it already has answers changed: false, and leaves the file (its
    last-modified time included) as it was.
    """
    (data / "calendar.ics").write_text(SEED)
    before = (data / "calendar.ics").read_text()
    result = call(action="update", event_id="sync-1", summary="Weekly sync")
    assert result["ok"] is True and result["changed"] is False, result
    assert (data / "calendar.ics").read_text() == before
    moved = call(action="update", event_id="sync-1", summary="Weekly sync v2")
    assert moved["ok"] is True and moved["changed"] is True


def test_an_update_that_names_nothing_is_refused(data):
    (data / "calendar.ics").write_text(SEED)
    result = call(action="update", event_id="sync-1")
    assert result["ok"] is False and result["error"].startswith("There is nothing to change"), result


@pytest.mark.parametrize(
    "args, message",
    [
        ({"page": -1}, "page: must be 0 or more"),
        ({"limit": 0}, "limit: must be from 1 to 100"),
        ({"limit": 101}, "limit: must be from 1 to 100"),
    ],
)
def test_a_bad_page_or_limit_is_refused_in_one_plain_line(data, args, message):
    (data / "calendar.ics").write_text(SEED)
    result = call(action="list", **args)
    assert result["ok"] is False and result["error"] == message, result


def test_a_value_the_calendar_cannot_use_is_refused_in_plain_words(data):
    result = call(action="create", summary="x", start_date="2025-13-45", end_date="2025-13-46")
    assert result["ok"] is False
    assert result["error"] == (
        "start.date: Invalid date format (expected YYYY-MM-DD): 2025-13-45; "
        "end.date: Invalid date format (expected YYYY-MM-DD): 2025-13-46"
    )


MIXED = SEED.replace("DTSTART:20250310T100000Z", "DTSTART;VALUE=DATE:20250310")


def test_a_summary_only_update_of_an_event_stored_with_a_mixed_pair_works(data):
    """Only a start or end the update sets is checked: an event already stored with a date start and a timed
    end can still be renamed.
    """
    (data / "calendar.ics").write_text(MIXED)
    result = call(action="update", event_id="sync-1", summary="Renamed")
    assert result["ok"] is True and result["changed"] is True, result
    assert read("sync-1")["summary"] == "Renamed"


def test_a_start_only_change_that_makes_a_mixed_pair_names_start(data):
    from tools._meta_tools import CalendarInput, calendar

    (data / "calendar.ics").write_text(SEED)
    refused = asyncio.run(calendar(CalendarInput(action="update", event_id="sync-1", start_date="2025-03-10")))
    assert refused.is_error
    error = refused.structured_content["error"]
    assert error["field"] == "start" and error["message"].startswith("start: "), error


def test_creating_an_event_with_a_date_start_and_a_timed_end_is_refused(data):
    result = call(action="create", summary="x", start_date="2025-03-10", end_datetime="2025-03-10T11:00:00Z")
    assert result["ok"] is False and "both be dates" in result["error"], result
    assert not (data / "calendar.ics").exists() or "SUMMARY:x" not in (data / "calendar.ics").read_text()


def _through_server(arguments: dict):
    import main
    from fastmcp import Client

    async def go():
        async with Client(main.mcp) as client:
            return await client.call_tool_mcp("calendar", arguments)

    return asyncio.run(go()).structuredContent


@pytest.fixture
def cast(tmp_path, monkeypatch):
    """The world's compiled mount table, naming the agent, the coordinator and one coworker."""
    table = tmp_path / "fs_tenancy.json"
    table.write_text(json.dumps({"target_agent": [], "coordinator": [], "priya_vca": []}))
    monkeypatch.setenv("ACTOR_FS_TENANCY", str(table))
    return table


@pytest.mark.parametrize("caller", ["nobody_in_this_world", "target_agnet"])
def test_a_caller_outside_the_cast_is_refused_no_caller(data, cast, caller):
    (data / "calendar.ics").write_text(SEED)
    envelope = _through_server({"request": {"action": "list"}, "caller_actor_id": caller})
    assert envelope["ok"] is False and envelope["error"]["code"] == "no_caller", envelope
    assert caller in envelope["error"]["message"]


@pytest.mark.parametrize("caller", ["target_agent", "priya_vca", "coordinator", "coordinator__clock"])
def test_callers_in_the_cast_and_the_world_are_served(data, cast, caller):
    (data / "calendar.ics").write_text(SEED)
    envelope = _through_server({"request": {"action": "list"}, "caller_actor_id": caller})
    assert envelope["ok"] is True, envelope


def test_with_no_cast_table_every_caller_is_known(data, monkeypatch, tmp_path):
    (data / "calendar.ics").write_text(SEED)
    monkeypatch.setenv("ACTOR_FS_TENANCY", str(tmp_path / "missing.json"))
    assert _through_server({"request": {"action": "list"}, "caller_actor_id": "anyone"})["ok"] is True

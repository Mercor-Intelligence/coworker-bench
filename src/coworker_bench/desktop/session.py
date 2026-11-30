"""One person's day at the desktop: a live session over one world.

The person gets the agent's world and nothing more: each action is one tool call as the seat's
actor, so the day is graded the way an agent's is. A day opens in a briefing (clock stopped, reads
only); Start opens it and office time runs at `pace`.
"""

from __future__ import annotations

import json
import math
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from coworker_bench.compiler import compile_task
from coworker_bench.compiler.seat import SEAT_DIR
from coworker_bench.desktop import assistant, papers
from coworker_bench.desktop.brief import for_person
from coworker_bench.desktop.link import LinkBroken, LinkUnsent, McpLink, loop_argv, once_argv
from coworker_bench.desktop.world import SNAPSHOT_IN_WORLD, WORLD_PYTHON, DockerWorld, coworker_key_error
from coworker_bench.task.identity import TA_ID

TASK_FILE = "task.manifest.json"
_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_COORDINATOR = "/.apps_data/.coordinator/checkpoint_observations"
_DELIVERIES_PATH = f"{_COORDINATOR}/deliveries.jsonl"
_TIMELINE_PATH = f"{_COORDINATOR}/timeline.jsonl"
_MAILBOX = "/.apps_data/mail/inbox.mbox"
_MAIL_DIRECTORY = "/.apps_data/mail/directory.json"
_COORDINATOR_CONFIG = Path("coordinator_state") / "config" / "config.json"
_DRIVE_GUIDE_SCRIPT = (
    "cd /filesystem && find . -type f ! -path './seat/*' | sort | while read -r f; "
    'do t=\'\'; grep -Iq . "$f" && t="$(head -n 1 "$f" | cut -c1-160)"; printf \'%s\\t%s\\n\' "${f#./}" "$t"; done'
)
# A coworker turn started by the running clock is not awaited by `await_next`, which would hop the
# day past it, so a skip first waits for running turns, up to this long.
_TURNS_SETTLE_TIMEOUT_S = 180
_TURNS_POLL_S = 1.0
# Calls that move the clock. While one runs every other call waits for it: a read in that window
# would collect, as its own answer, the very message the wait is meant to stop at.
_TIME_TOOLS = frozenset({"await_next", "wait"})
_MAX_WAIT_S = 8 * 3600
# A briefing outlives a frozen tab: browsers put background tabs to sleep, and a laptop sleeps too.
BRIEFING_IDLE_LIMIT_S = 60 * 60
# Past Start, a quiet page pauses the day instead of ending it. Not shorter: a browser wakes a hidden
# tab's timers about once a minute, so a page in a background tab polls that rarely.
AWAY_AFTER_S = 2 * 60
_CALL_TIMEOUT_S = 120
# `await_next` holds until a coworker's turn finishes, and a turn may run up to its 480 s limit.
_WAIT_TIMEOUT_S = 600
_LINK_READY_TIMEOUT_S = 30
# Crossing a coworker's move holds the advance until their turn ends.
_ADVANCE_TIMEOUT_S = 600
_CLOCK_READ_TIMEOUT_S = 10
_WORLD_READ_TIMEOUT_S = 20
# Writing the final snapshot waits for running coworker turns to settle first.
_FINALIZE_TIMEOUT_S = 690
# How often the running clock is moved. Each move is one process started in the world's container.
_CLOCK_TICK_S = 2.0
PACES = (0.0, 1.0, 5.0, 8.0, 20.0, 60.0)  # world seconds per real second (0 is paused)
# 8x puts an office day of 8.5 to 9 hours at about an hour of the person's time.
RUNNING_PACE = 8.0
# Before Start the person may look but not act: a write then would happen at the opening minute for
# free, which no agent gets.
_READ_TOOL_RE = re.compile(r"_(list|get|read|search)_")
_READ_CALENDAR_ACTIONS = ("list", "read")
INTERACTIONS_NAME = "interactions.jsonl"
_MAX_INTERACTION_BATCH = 1000
_MAX_INTERACTION_CHARS = 4000
_MAX_INTERACTIONS_BYTES = 50 * 1024 * 1024
_NO_SESSION = {"error": "no active desktop session", "code": 409}


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def is_read_only(tool: str, args: Any) -> bool:
    if tool in ("__list__", "__schema__", "get_time"):
        return True
    if tool == "calendar_server_calendar":
        request = (args or {}).get("request") or {}
        return request.get("action") in _READ_CALENDAR_ACTIONS
    return bool(_READ_TOOL_RE.search(tool))


def _valid_wait(args: Any) -> bool:
    seconds = (args or {}).get("seconds")
    return (
        isinstance(seconds, (int, float))
        and not isinstance(seconds, bool)
        and math.isfinite(seconds)
        and 1 <= seconds <= _MAX_WAIT_S
    )


def seat_of(task_dir: Path) -> dict:
    """The position and account name of the seat, and nothing of the scenario."""
    manifest = json.loads((task_dir / TASK_FILE).read_text(encoding="utf-8"))
    agent = manifest.get("targetAgent") or {}
    occupation = agent.get("occupation")
    return {
        "name": agent.get("name") or "",
        "position": occupation.get("label", "") if isinstance(occupation, dict) else str(occupation or ""),
    }


class DesktopSession:
    """The one live session. Every change of state happens under `self.lock`; ending runs in a thread."""

    def __init__(
        self,
        tasks: dict[str, Path],
        sessions_dir: Path,
        image: str,
        owner: str,
        *,
        grade: bool = True,
        assistant_model: str | None = None,
    ):
        self.tasks, self.sessions_dir, self.image, self.owner, self.grades = tasks, sessions_dir, image, owner, grade
        self.assistant_model = assistant_model  # None: no assistant on the laptop
        self.lock = threading.RLock()
        self._time_done = threading.Condition(self.lock)
        self._link_lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self.id: str | None = None
        self.task: str | None = None
        self.dir: Path | None = None  # this session's folder: the task file, build/, logs and the grade
        self.world: DockerWorld | None = None
        self.status = "idle"  # idle | starting | active | ending | ended | error
        self.error: str | None = None
        self.last_seen: float | None = None
        self.ended: float | None = None  # when the person ended the day; saving and grading come after
        self.paused = True  # a day opens paused: the person presses Start
        self.pace = RUNNING_PACE
        self.phase = "briefing"  # briefing | working
        self.begun_sim: str | None = None
        self.in_flight = 0  # calls running now; the running clock holds still for them
        self.away_since: float | None = None  # the clock is stopped until the person says they are back
        self.away_spans: list[dict] = []
        self.waiting = False  # a clock-moving call is running; other calls queue behind it
        self.clock: dict = {}
        self.grade: dict | None = None
        self._link: McpLink | None = None
        self._link_failed = False  # the helper would not start in this world; every call runs by itself
        self._assistant: assistant.Assistant | None = None  # made on the person's first message to it

    @property
    def build(self) -> Path:
        assert self.dir is not None
        return self.dir / "build"

    def listing(self) -> dict:
        rows = []
        for slug, task_dir in self.tasks.items():
            played = (
                sorted((self.sessions_dir / slug).glob("*/session.json")) if (self.sessions_dir / slug).is_dir() else []
            )
            rows.append({"task": slug, **seat_of(task_dir), "played": len(played)})
        return {
            "tasks": rows,
            "image": self.image,
            "assistant": self.assistant_model,
            "coworkerKeyError": coworker_key_error(),
        }

    def start(self, slug: str) -> dict:
        with self.lock:
            if self.status in ("starting", "active", "ending"):
                return {"error": f"a desktop session is already live ({self.task})", "code": 409}
            task_dir = self.tasks.get(slug)
            if task_dir is None:
                return {"error": "no such task", "code": 404}
            if problem := coworker_key_error():
                return {"error": f"The coworkers cannot be reached: {problem}.", "code": 400}
            sid = secrets.token_hex(8)
            self._reset()
            self.id, self.task, self.dir = sid, slug, self.sessions_dir / slug / sid
            self.world = DockerWorld(self.image, f"cb-desktop-{sid}", self.owner)
            self.status, self.last_seen = "starting", time.time()
            threading.Thread(target=self._boot, args=(task_dir,), daemon=True, name=f"desktop-boot-{sid}").start()
            return {"session": sid, "task": slug, "status": self.status}

    def _boot(self, task_dir: Path) -> None:
        assert self.dir is not None and self.world is not None
        try:
            self.dir.mkdir(parents=True, mode=0o700)
            shutil.copyfile(task_dir / TASK_FILE, self.dir / TASK_FILE)
            compile_task(str(task_dir), str(self.build))
            self._zero_call_charges()
            with open(self.dir / "boot.log", "wb") as log:
                self.world.start(self.build, log)
            self._refresh_clock()
            with self.lock:
                if self.status == "starting":
                    self.status = "active"
            threading.Thread(target=self._drive, daemon=True, name=f"desktop-clock-{self.id}").start()
        except Exception as e:  # noqa: BLE001 - the session reports why its world did not come up
            with self.lock:
                self.status, self.error = "error", str(e)
            self.world.down()

    def _zero_call_charges(self) -> None:
        """Make calls free in this session's build: the running clock already bills the person's
        time, so charging each call too would count the same minutes twice."""
        path = self.build / _COORDINATOR_CONFIG
        config = json.loads(path.read_text(encoding="utf-8"))
        time_model = config.setdefault("time_model", {})
        time_model["reasoning"] = {**time_model.get("reasoning", {}), "mode": "fixed", "seconds": 0.0}
        time_model["tools"] = {"mode": "fixed", "seconds": 0.0}
        path.write_text(json.dumps(config, indent=2), encoding="utf-8")

    def _drive(self) -> None:
        """Advance the world's clock at `pace` while the day runs.

        A page that stops polling stops the clock once the day has begun; before Start,
        BRIEFING_IDLE_LIMIT_S without a poll ends the session."""
        last = time.time()
        while True:
            time.sleep(_CLOCK_TICK_S)
            with self.lock:
                if self.status != "active":
                    return
                close = self._quiet_page()
                paused, pace, busy = self.paused or self.away_since is not None, self.pace, self.in_flight > 0
            if close:
                self.end(grade=False, abandoned=True)
                return
            dt = time.time() - last
            last = time.time()
            if paused or pace <= 0 or busy:  # a call in flight is the system's time, not the person's
                continue
            # Crossing a coworker's move blocks here while their turn runs: that is the world working.
            self._advance(round(pace * dt, 3))
            last = time.time()  # the advance itself (possibly long) is not billed to the next tick

    def _advance(self, seconds: float) -> None:
        assert self.world is not None
        code, raw = self.world.http(
            "POST", "/coordinator/clock/advance", {"seconds": seconds}, timeout=_ADVANCE_TIMEOUT_S
        )
        if code == 200:
            self._set_clock(raw)

    def _refresh_clock(self) -> None:
        assert self.world is not None
        code, raw = self.world.http("GET", "/coordinator/clock", timeout=_CLOCK_READ_TIMEOUT_S)
        if code == 200:
            self._set_clock(raw)

    def _set_clock(self, raw: bytes) -> None:
        try:
            self.clock = json.loads(raw)
        except ValueError:
            pass

    def _sim_now(self) -> str | None:
        return (self.clock or {}).get("virtual_now") or (self.clock or {}).get("now")

    def _quiet_page(self) -> bool:
        """Under the lock: stop a started day's clock once its page goes quiet. True: close the briefing."""
        idle = time.time() - (self.last_seen or time.time())
        if self.phase == "working":
            if idle > AWAY_AFTER_S and self.away_since is None:
                self.away_since = time.time()
            return False
        return idle > BRIEFING_IDLE_LIMIT_S

    def _live(self, sid: str) -> bool:
        """Under the lock: is `sid` the active session? Counts as a sign of life from its page."""
        if not sid or sid != self.id or self.status != "active":
            return False
        self.last_seen = time.time()
        return True

    def set_away(self, sid: str, away: bool) -> dict:
        """Stop the day's clock while nobody is at the desktop, until the person says they are back."""
        with self.lock:
            if not self._live(sid):
                return _NO_SESSION
            if self.phase != "working":
                return {"error": "the day has not started", "code": 409}
            if away and self.away_since is None:
                self.away_since = time.time()
            elif not away and self.away_since is not None:
                self.away_spans.append({"from": self.away_since, "to": time.time(), "sim": self._sim_now()})
                self.away_since = None
            return {"ok": True, "away": self.away_since is not None}

    def set_clock(self, sid: str, paused: bool | None = None, pace: float | None = None) -> dict:
        with self.lock:
            if not self._live(sid):
                return _NO_SESSION
            if self.phase == "briefing" and paused is False:
                return {"error": "the clock starts when you press Start", "code": 409}
            if paused is not None:
                self.paused = bool(paused)
            if pace is not None:
                try:
                    wanted = float(pace)
                except (TypeError, ValueError):
                    return {"error": "bad pace", "code": 400}
                self.pace = min(PACES[1:], key=lambda preset: abs(preset - wanted))
            return {"ok": True, "paused": self.paused, "pace": self.pace, "clock": self.clock}

    def begin(self, sid: str) -> dict:
        """Leave the briefing: actions open up and the office clock starts."""
        with self.lock:
            if not self._live(sid):
                return _NO_SESSION
            if self.phase == "briefing":
                self.phase, self.paused = "working", False
                self.begun_sim = self._sim_now()
            return {"ok": True, "phase": self.phase, "paused": self.paused}

    def act(self, sid: str, tool: str, args: Any) -> dict:
        with self.lock:
            if not self._live(sid):
                return _NO_SESSION
            briefing = self.phase == "briefing"
        if not isinstance(tool, str) or not _ID_RE.match(tool):
            return {"error": "invalid tool name", "code": 400}
        if not isinstance(args, dict):
            return {"error": "a call's arguments are a JSON object", "code": 400}
        if briefing and not is_read_only(tool, args):
            return {
                "error": "You can look around, but nothing can be sent or changed until you press Start my day.",
                "code": 409,
            }
        if tool == "wait" and not _valid_wait(args):
            return {"error": f"Wait needs a number of seconds between 1 and {_MAX_WAIT_S}.", "code": 400}
        moves_clock = tool in _TIME_TOOLS
        with self.lock:
            if moves_clock and self.waiting:
                return {"error": "Already waiting.", "code": 409}
            if not moves_clock and not self._time_done.wait_for(
                lambda: not self.waiting, timeout=_TURNS_SETTLE_TIMEOUT_S + _WAIT_TIMEOUT_S
            ):
                return {"error": "Still waiting for the clock. Try again in a moment.", "code": 409}
            self.in_flight += 1
            if moves_clock:
                self.waiting = True
        try:
            if moves_clock:
                self._settle_coworker_turns()
            linked = self._linked_call(tool, args)
            if linked is not None:
                return linked
            assert self.world is not None
            done = self.world.exec(
                once_argv(WORLD_PYTHON, TA_ID, tool, args), timeout=_WAIT_TIMEOUT_S if moves_clock else _CALL_TIMEOUT_S
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            return {"error": "the call did not finish (is the world up?)", "detail": str(e), "code": 502}
        finally:
            with self.lock:
                self.in_flight -= 1
                if moves_clock:
                    self.waiting = False
                    self._time_done.notify_all()
        if done.returncode != 0:
            return {"error": "call failed", "stderr": (done.stderr or "")[-800:]}
        lines = [line for line in (done.stdout or "").splitlines() if line.strip()]
        try:
            return json.loads(lines[-1]) if lines else {"raw": ""}
        except ValueError:
            return {"raw": (done.stdout or "")[:2000]}

    def _read_lines(self, path: str) -> list[dict]:
        """The JSON lines of one of the world's own logs; nothing when it cannot be read."""
        records = []
        for line in self._cat(path).splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
        return records

    def _coworker_turns_running(self) -> int:
        """Coworker turns started and not yet finished, from the world's own timeline."""
        running: set[str] = set()
        for record in self._read_lines(_TIMELINE_PATH):
            run = record.get("run_id")
            if record.get("kind") == "vca_spawn" and run:
                running.add(run)
            elif record.get("kind") == "vca_exit":
                running.discard(run)
        return len(running)

    def _settle_coworker_turns(self) -> None:
        deadline = time.time() + _TURNS_SETTLE_TIMEOUT_S
        while self._coworker_turns_running() and time.time() < deadline:
            time.sleep(_TURNS_POLL_S)

    def _linked_call(self, tool: str, args: dict) -> dict | None:
        """The call over the open link, or None to run it by itself instead.

        A clock-moving call always runs by itself: it can hold for minutes and would block the link.
        So does the schema listing: it is one call a day and larger than a link line may carry."""
        if tool in _TIME_TOOLS or tool == "__schema__":
            return None
        assert self.world is not None
        with self._link_lock:
            if self._link is None and not self._link_failed:
                try:
                    self._link = McpLink(self.world.stream(loop_argv(WORLD_PYTHON, TA_ID)), _LINK_READY_TIMEOUT_S)
                except (LinkUnsent, OSError, RuntimeError):
                    self._link_failed = True
            link = self._link
        if link is None:
            return None
        try:
            return link.call(tool, args, _CALL_TIMEOUT_S)
        except LinkUnsent:
            self._drop_link(link)
            return None
        except LinkBroken:
            self._drop_link(link)
            if is_read_only(tool, args):
                return None
            # Running a send again could send it twice; the person checks and decides.
            return {
                "error": "The desktop lost its connection during this action. Check whether it went through before trying again.",
                "code": 502,
            }

    def _drop_link(self, link: McpLink) -> None:
        with self._link_lock:
            if self._link is link:
                self._link = None
        link.close()

    def tools(self, sid: str) -> dict:
        return self.act(sid, "__list__", {})

    def desktop(self, sid: str) -> dict:
        """The papers beside the laptop: the seat's folder, its identity and the agent's instructions
        as written to a person. Read from the build, not through a tool, so reading them adds no call
        an agent would not make."""
        with self.lock:
            if not self._live(sid) or self.dir is None:
                return _NO_SESSION
            build, task_file = self.build, self.dir / TASK_FILE
        seat_dir = build / "seed_filesystem" / SEAT_DIR
        seat = [
            {"name": p.name, "text": p.read_text(encoding="utf-8", errors="replace")}
            for p in (seat_dir.glob("*.md") if seat_dir.is_dir() else [])
            if p.is_file()
        ]
        seat.sort(key=lambda f: (f["name"] != "START-HERE.md", f["name"]))
        try:
            messages = json.loads((build / "initial_messages.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            messages = []
        instructions = "\n\n".join(m.get("content", "") for m in messages if isinstance(m.get("content"), str))
        me, address = self._identity(build, task_file)
        position = seat_of(task_file.parent)["position"]
        kickstart = "\n".join(
            [
                f"Position:        {position}",
                f"Identity:        {me} <{address}>",
                f"Seat folder:     /filesystem/{SEAT_DIR}/",
            ]
        )
        handbook = next((f["text"] for f in seat if f["name"] == "handbook.md"), "")
        directory = self._cat(_MAIL_DIRECTORY) if address else ""
        senders = papers.senders_to(self._cat(_MAILBOX), directory, address) if address else []
        return {
            "seat": seat,
            "kickstart": kickstart,
            "brief": for_person(instructions),
            "people": papers.people_of(handbook, senders, me),
            "addressBook": papers.colleagues_of(directory, address),
            "drive": self._drive_guide(),
        }

    @staticmethod
    def _identity(build: Path, task_file: Path) -> tuple[str, str]:
        """The seat's name and mail address: the mail app's own record of it, else the task's name."""
        name = seat_of(task_file.parent)["name"]
        try:
            identities = json.loads((build / "seed_appsdata" / "mail" / "identities.json").read_text(encoding="utf-8"))
            mine = identities.get(TA_ID) or {}
        except (OSError, ValueError, AttributeError):
            mine = {}
        return str(mine.get("name") or name), str(mine.get("email") or "")

    def _cat(self, path: str) -> str:
        assert self.world is not None
        try:
            done = self.world.exec(["cat", path], timeout=_WORLD_READ_TIMEOUT_S)
        except (subprocess.TimeoutExpired, OSError):
            return ""
        return done.stdout or "" if done.returncode == 0 else ""

    def _drive_guide(self) -> list[dict]:
        """Every file on the shared drive outside the seat's folder, with the title its first line gives."""
        assert self.world is not None
        try:
            done = self.world.exec(["sh", "-c", _DRIVE_GUIDE_SCRIPT], timeout=_WORLD_READ_TIMEOUT_S)
        except (subprocess.TimeoutExpired, OSError):
            return []
        guide = []
        for line in (done.stdout or "").splitlines() if done.returncode == 0 else []:
            path, _, first = line.partition("\t")
            if path:
                guide.append({"path": path, "title": first.lstrip("# ").strip()[:120]})
        return guide

    def state(self, sid: str) -> dict:
        with self.lock:
            if not sid:
                # A page that was reloaded finds the live session here instead of guessing its id.
                if self.id is None:
                    return {"session": None, "status": "idle", "assistant": bool(self.assistant_model)}
                sid = self.id
            if sid != self.id:
                return {"error": "unknown session", "code": 404}
            self.last_seen = time.time()
            status = self.status
            base = {
                "session": self.id,
                "task": self.task,
                "status": status,
                "paused": self.paused,
                "pace": self.pace,
                "clock": self.clock,
                "clockPolicy": "running",
                "phase": self.phase,
                "assistant": bool(self.assistant_model),
                "grade": self.grade,
                "endedAt": self.ended,
                # A wait still running survives a reload: the page holds its controls until it ends.
                "waiting": self.waiting,
                "awaySince": self.away_since,
                "awaySpans": list(self.away_spans),
                # Not `error`: a failed session is a state to show, not a failed poll.
                "failure": self.error,
            }
            log = self.dir / "boot.log" if self.dir else None
        if status == "starting" and log and log.exists():
            base["log"] = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:])
        if status == "active":
            base["arrivals"] = self._arrivals()
            self._refresh_clock()
            base["clock"] = self.clock
        return base

    def _arrivals(self) -> dict[str, int]:
        """How many deliveries have reached the seat, per app: what a mail or chat client's badge
        counts. Counts only; what arrived is read through the seat's own tools."""
        counts: dict[str, int] = {}
        for record in self._read_lines(_DELIVERIES_PATH):
            if record.get("recipient_actor_id") == TA_ID:
                app = str(record.get("app", ""))
                counts[app] = counts.get(app, 0) + 1
        return counts

    def record_interactions(self, sid: str, events: Any) -> dict:
        """Append the page's clicks, keys and focus changes to the session's interaction log."""
        with self.lock:
            if sid != self.id or self.status not in ("active", "ending") or self.dir is None:
                return _NO_SESSION
            path = self.dir / INTERACTIONS_NAME
        if not isinstance(events, list) or len(events) > _MAX_INTERACTION_BATCH:
            return {"error": "bad interaction batch", "code": 400}
        if path.exists() and path.stat().st_size > _MAX_INTERACTIONS_BYTES:
            return {"error": "interaction log is full", "code": 413}
        sim = self._sim_now()
        with self.lock, path.open("a", encoding="utf-8") as log:
            for event in events:
                if not isinstance(event, dict):
                    continue
                line = json.dumps({**event, "sim": sim, "phase": self.phase}, default=str)
                if len(line) > _MAX_INTERACTION_CHARS:
                    # Cut whole, never mid-string: every line stays one record that parses.
                    line = json.dumps(
                        {
                            "t": event.get("t"),
                            "at": event.get("at"),
                            "sim": sim,
                            "phase": self.phase,
                            "oversized": len(line),
                        },
                        default=str,
                    )
                log.write(line + "\n")
        return {"ok": True, "count": len(events)}

    def _assistant_for(self, sid: str) -> assistant.Assistant | dict:
        """The day's assistant, briefed from the papers and the world's tool schemas on its first use."""
        with self.lock:
            if not self._live(sid) or self.dir is None:
                return _NO_SESSION
            if self.assistant_model is None:
                return {"error": "this desktop was started without an assistant", "code": 404}
            if self._assistant is not None:
                return self._assistant
            transcript = self.dir / assistant.TRANSCRIPT_NAME
        briefing = self.desktop(sid)
        if "error" in briefing:
            return briefing
        listing = self.act(sid, "__schema__", {})
        if "error" in listing:
            return listing

        def now() -> str | None:
            self._refresh_clock()
            return self._sim_now()

        def record(step: dict) -> None:
            line = json.dumps({"at": now_iso(), "sim": self._sim_now(), "phase": self.phase, **step}, default=str)
            with self.lock, transcript.open("a", encoding="utf-8") as log:
                log.write(line + "\n")

        with self.lock:
            if self._assistant is None:
                self._assistant = assistant.Assistant(
                    briefing,
                    listing.get("tools") or [],
                    lambda tool, args: self.act(sid, tool, args),
                    lambda tool, args: not is_read_only(tool, args),
                    record,
                    self.assistant_model,
                    now=now,
                )
            return self._assistant

    def assistant_send(self, sid: str, text: Any) -> dict:
        """The person's next message; the assistant answers on its own thread (`assistant_state`)."""
        agent = self._assistant_for(sid)
        return agent if isinstance(agent, dict) else agent.send(text if isinstance(text, str) else "")

    def assistant_state(self, sid: str) -> dict:
        agent = self._assistant_for(sid)
        return agent if isinstance(agent, dict) else agent.state()

    def assistant_approve(self, sid: str, step: Any, approve: bool) -> dict:
        """The person's answer to a held action: run it as their own call, or tell the assistant no."""
        agent = self._assistant_for(sid)
        if isinstance(agent, dict):
            return agent
        with self.lock:
            briefing = self.phase == "briefing"
        if approve and briefing:  # `act` would refuse the write, and the step would still read as approved
            return {"error": "Press Start my day before approving an action.", "code": 409}
        return agent.approve(str(step), approve)

    def end(self, sid: str | None = None, grade: bool = True, abandoned: bool = False) -> dict:
        with self.lock:
            if sid is not None and sid != self.id:
                return {"error": "unknown session", "code": 404}
            if self.status not in ("active", "starting"):
                return {"error": "no live session to end", "code": 409}
            booted = self.status == "active"
            self.status, self.ended = "ending", time.time()
        threading.Thread(
            target=self._finish,
            args=(grade and self.grades and booted, abandoned),
            daemon=True,
            name=f"desktop-end-{self.id}",
        ).start()
        return {"session": self.id, "status": "ending"}

    def _finish(self, grade: bool, abandoned: bool) -> None:
        assert self.dir is not None and self.world is not None
        outcome: tuple[str, str | None] = ("ended", "the page went quiet before the day started" if abandoned else None)
        try:
            snapshot = self.build / "final_snapshot.tar.gz"
            # The world writes its snapshot once; after a sign-off it already has, and this changes nothing.
            self.world.http("POST", "/data/finalize", {"ended": "stopped"}, timeout=_FINALIZE_TIMEOUT_S)
            saved = self.world.copy_out(SNAPSHOT_IN_WORLD, snapshot)
            if grade and not saved:
                raise RuntimeError("the world wrote no final snapshot")
            if grade:
                self.grade = self._grade(snapshot)
                (self.dir / "grade.json").write_text(json.dumps(self.grade, indent=2), encoding="utf-8")
            self._record(saved)
        except Exception as e:  # noqa: BLE001 - the session reports why its day could not be saved
            outcome = ("error", str(e))
        if self._link is not None:
            self._drop_link(self._link)
        # Down before the status flips, so the next day never starts while this world is still stopping.
        self.world.down()
        with self.lock:
            self.status, self.error = outcome

    def _grade(self, snapshot: Path) -> dict:
        """The grade of the day, as `cb grade` gives it. A grade that could not run is reported, not raised."""
        from coworker_bench.grader.grade import grade
        from coworker_bench.grader.inputs import GradeInputs

        try:
            return grade(GradeInputs.from_build(self.build, snapshot)).model_dump(mode="json")
        except (Exception, SystemExit) as e:  # noqa: BLE001 - a missing judge key must not lose the saved day
            return {"overall": "ERROR", "error": str(e), "checks": []}

    def _record(self, saved: bool) -> None:
        assert self.dir is not None
        record = {
            "session": self.id,
            "task": self.task,
            "player": "person at the desktop",
            "assistant": self.assistant_model,
            "created": now_iso(),
            "snapshot": "build/final_snapshot.tar.gz" if saved else None,
            "grade": (self.grade or {}).get("overall"),
            "clock": {"pace": self.pace, "begunSim": self.begun_sim},
            "awaySpans": self.away_spans,
        }
        (self.dir / "session.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    def shutdown(self) -> None:
        """Stop the world of a live session without saving it: the desktop itself is stopping."""
        with self.lock:
            world, live = self.world, self.status in ("starting", "active", "ending")
        if world is not None and live:
            world.down()

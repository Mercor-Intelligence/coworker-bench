"""The fairness check: static lints for defects that fail green, where the run looks healthy but the
thing the task meant to measure never happened.

It reports checks with no `fairBecause` or no evidence, events and moves scheduled past the clock end or
beyond what the gold's `wait` budget reaches, chat-seed folders bound to no declared space, gold waiting
on a coworker that can never reply, and seed content dated after `clock.start_time`.

ERROR means the fact or beat cannot occur and fails the rung. WARN means suspicious but legitimate in
some designs, and exits 0, so that a warning never blocks the climb and gets switched off.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, timedelta
from pathlib import Path

from coworker_bench.task.cast import chat_senders, scripted_lines
from coworker_bench.task.identity import COORDINATOR_ID, event_actor_id
from coworker_bench.task.loader import parse_manifest
from coworker_bench.task.model import Task
from coworker_bench.task.time_model import sim_instant

ERROR, WARN = "ERROR", "WARN"

TARGET = "target_agent"
COORDINATOR = COORDINATOR_ID


@dataclass
class Finding:
    level: str  # ERROR | WARN
    kind: str  # event-after-day-end | seed-postdates-clock | chat-seed-orphan | …
    where: str  # the check, event, move, file or gold step it is about
    message: str

    def __str__(self):
        return f"[{self.level}] {self.where}: {self.message}"


def emitters_of(task: Task) -> dict[str, str]:
    """event id → the `actor_id` recorded as the caller when it fires."""
    senders = chat_senders(task)
    out: dict[str, str] = {ev.id: event_actor_id(ev, senders) for ev in scripted_lines(task)}
    for a in task.played:
        for move in a.vca.moves:
            out[move.id] = a.id
    return out


def _emit_capability(task: Task) -> dict[str, str | None]:
    """actor id → None if it can emit recorded calls, else the reason it never can."""
    caps: dict[str, str | None] = {TARGET: None, COORDINATOR: None}
    for a in task.played:
        vca = a.vca
        if vca.away and not vca.moves:
            caps[a.id] = (
                "away with no authored moves — mail is delivered but it never spends a turn, so it emits no calls"
            )
        else:
            caps[a.id] = None
    return caps


def _lint_fair_because(task: Task, findings: list[Finding]) -> None:
    for c in task.checks:
        if not c.fairBecause:
            findings.append(
                Finding(
                    WARN,
                    "graded-check-no-fair-because",
                    c.id,
                    "gives no reason the agent could know this was expected — add a `fairBecause` reason "
                    "with refs to where the agent learns it",
                )
            )
        if not c.evidence:
            findings.append(
                Finding(
                    WARN,
                    "graded-check-no-evidence",
                    c.id,
                    "names no evidence ref — if the claim is read from a specific file, mailbox or "
                    "channel, name it in `evidence` so the judge looks there first",
                )
            )


def _clock_field(task: Task, key: str) -> str | None:
    """A clock field as written in the task, or None when it is not set."""
    return task.environment.clock_settings().get(key) or None


def _beats(task: Task) -> list[tuple[str, str]]:
    """Every event and move set to fire at a time: (its id, its `at`)."""
    return [(bid, at) for bid, at, _ in _delayed_beats(task)]


def _delayed_beats(task: Task) -> list[tuple[str, str, int]]:
    """Every event and move set to fire at a time: (its id, its `at`, seconds it waits after `at`).

    The wait is a move's own `delaySeconds` plus its say action's, or an event action's."""
    out = [(ev.id, ev.trigger.at, (ev.action.delaySeconds or 0) if ev.action else 0) for ev in task.environment.events]
    out += [
        (
            move.id,
            move.trigger.at,
            move.delaySeconds + ((move.say.action.delaySeconds or 0) if move.say and move.say.action else 0),
        )
        for a in task.played
        for move in a.vca.moves
    ]
    return [beat for beat in out if beat[1]]


def _lint_beat_horizon(task: Task, findings: list[Finding]) -> None:
    """An event or move set after the day ends can never fire. Without `clock.end_time` it warns instead of passing silently."""
    beats = _delayed_beats(task)
    end = _clock_field(task, "end_time")
    if end is None:
        if beats:
            findings.append(
                Finding(
                    WARN,
                    "timed-events-unchecked",
                    f"{len(beats)} timed event(s) or move(s)",
                    "the clock has no end_time, so nothing checked that they fire before the day ends",
                )
            )
        return
    for bid, at, delay in beats:
        if sim_instant(at) + timedelta(seconds=delay) > sim_instant(end):
            when = f"{at} plus a {delay}s delay" if delay else at
            findings.append(
                Finding(
                    ERROR,
                    "event-after-day-end",
                    bid,
                    f"set to fire at {when}, but the clock ends at {end}, so it never fires and a check "
                    f"that depends on it cannot be passed",
                )
            )


# `wait(seconds)` advances by an authored duration, so it has a static bound; `await_next` depends on
# runtime behavior and has none.
_AWAIT, _WAIT = "await_next", "wait"


def _leaf_calls(leaf) -> list[dict]:
    """The leaf's scripted target calls, flat (a turn is one call dict or a list of parallel ones)."""
    calls: list[dict] = []
    for turn in leaf.target or []:
        # The runtime accepts any iterable as a parallel turn; a tuple-shaped turn's waits must still count.
        group = [turn] if isinstance(turn, dict) else list(turn)
        calls.extend(c for c in group if isinstance(c, dict))
    return calls


def _optimistic_reach(calls: list[dict]) -> float | None:
    """The best-case sim-time (seconds past clock start) this script reaches: the sum of its waits.
    None when it calls `await_next` or has an invalid wait, since reach then has no static bound."""
    reach = 0.0
    for call in calls:
        tool = call.get("tool")
        if tool == _AWAIT:
            return None
        if tool == _WAIT:
            seconds = (call.get("args") or {}).get("seconds")
            if (
                isinstance(seconds, bool)
                or not isinstance(seconds, (int, float))
                or not math.isfinite(seconds)
                or seconds < 0
            ):
                return None
            reach += seconds
    return reach


def _lint_gold_beat_reachability(task: Task, task_dir: Path | None, findings: list[Finding]) -> None:
    """A timed beat beyond the gold's time budget never fires in the gold run, yet the leaf still passes.
    A WARN, since the gold may legitimately end before late ambience."""
    if task_dir is None:
        return
    beats = _beats(task)
    if not beats:
        return
    start = _clock_field(task, "start_time")
    if start is None:
        return
    start_dt = sim_instant(start)
    offsets = [(bid, at, (sim_instant(at) - start_dt).total_seconds()) for bid, at in beats]

    if task.goldExecution is None:
        earliest = min(off for _, _, off in offsets)
        findings.append(
            Finding(
                WARN,
                "timed-events-without-gold",
                "gold",
                f"the task has {len(beats)} timed event(s) or move(s), the first {earliest:.0f}s after "
                f"the clock starts, and no `goldExecution`, so nothing checked that a passing run lasts "
                f"long enough to see them",
            )
        )
        return

    # A broken gold becomes a finding, so a --sweep is not aborted.
    try:
        from coworker_bench.compiler.gold_execution import lower_gold_execution

        leaves = lower_gold_execution(task.goldExecution)
    except (Exception, SystemExit) as e:  # noqa: BLE001
        findings.append(
            Finding(
                WARN,
                "gold-reach-unchecked",
                "gold",
                f"failed to load ({type(e).__name__}: {e}), so nothing checked which timed events and moves it reaches",
            )
        )
        return

    # A leaf expecting FAIL or VOID may stop short of later beats.
    for leaf in leaves:
        if leaf.expected_overall != "PASS":
            continue
        reach = _optimistic_reach(_leaf_calls(leaf))
        if reach is None:
            continue
        for bid, at, off in offsets:
            if off > reach:
                findings.append(
                    Finding(
                        WARN,
                        "event-unreachable-by-gold",
                        bid,
                        f"set to fire at {at}, {off:.0f}s after the clock starts, but gold leaf "
                        f"{leaf.name!r} waits only {reach:.0f}s in all (the sum of its wait calls; it "
                        f"never calls await_next), so it never fires in that leaf",
                    )
                )


def _lint_gold_dead_lanes(task: Task, findings: list[Finding]) -> None:
    """Gold waiting on a coworker that can never reply is a dead end."""
    caps = _emit_capability(task)
    by_name = {a.name.lower(): a.id for a in task.played}
    for st in task.goldPath:
        if st.phase not in ("wait", "interact"):
            continue
        for who in st.with_ or []:
            aid = who if who in caps else by_name.get(str(who).lower())
            if aid and caps.get(aid) is not None:
                findings.append(
                    Finding(
                        WARN,
                        "gold-awaits-dead-lane",
                        f"gold step {st.n}",
                        f"phase {st.phase!r} engages {who!r}, but that actor {caps[aid]} — a reply can "
                        f"never arrive, so the step cannot complete as written",
                    )
                )


def _lint_chat_seed(task: Task, task_dir: Path | None, findings: list[Finding]) -> None:
    """Authored channel history is bound by path; a directory with no declared space id is silently dropped."""
    if task_dir is None:
        return
    from coworker_bench.compiler.chat_seed import iter_chat_history_files

    declared = {s.id for app in task.environment.apps if app.type == "chat" for s in (app.spaces or [])}
    for space_id, path in iter_chat_history_files(Path(task_dir)):
        if space_id not in declared:
            findings.append(
                Finding(
                    WARN,
                    "chat-seed-orphan",
                    str(path.relative_to(task_dir)),
                    f"no chat space declares id {space_id!r}, so the compiler never reads this "
                    f"history — it is silently dropped and the agent cannot see it"
                    + (f" (declared: {', '.join(sorted(declared)) or 'none'})"),
                )
            )


# The mail seed surfaces the freshness lint reads; keep in step with the coverage note in `_lint_seed_freshness`.
_MAIL_SEED_SUFFIXES = (".mbox", ".eml")


def _fmt_offset(delta) -> str:
    """A timedelta as `1d 2h 25m`."""
    mins = int(delta.total_seconds() // 60)
    days, rem = divmod(mins, 1440)
    hours, minutes = divmod(rem, 60)
    return " ".join(
        p
        for p in (
            f"{days}d" if days else "",
            f"{hours}h" if hours else "",
            f"{minutes}m" if minutes or not (days or hours) else "",
        )
        if p
    )


def _as_utc(dt):
    """Naive stamps are UTC; comparing across an unstated offset would hide an hour's violation."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _mail_seed_stamps(path: Path, rel: str, findings: list[Finding]):
    """(where, raw stamp, parsed datetime) for every message in an mbox/eml seed file."""
    from email import message_from_bytes
    from email.utils import parsedate_to_datetime

    from coworker_bench.environment.apps._shared.world_contract.world_contract.mailfmt import Mbox, header_text

    try:
        # create=False: mailbox.mbox would otherwise create a file at a path that has vanished.
        msgs = (
            list(Mbox(str(path), create=False)) if path.suffix == ".mbox" else [message_from_bytes(path.read_bytes())]
        )
    except Exception as e:  # noqa: BLE001 — a malformed seed is a finding, never a crashed sweep
        findings.append(
            Finding(
                WARN,
                "seed-mail-unreadable",
                rel,
                f"could not be read as mail ({type(e).__name__}: {e}) — its timestamps were NOT checked, "
                f"so this file is unproven rather than clean",
            )
        )
        return
    for i, msg in enumerate(msgs, 1):
        try:
            mid = header_text(msg, "Message-ID").strip() or f"message {i}"
            stamp = header_text(msg, "Date").strip()
        except Exception:  # noqa: BLE001 — one broken header is one message, not the whole file
            continue
        if not stamp:
            continue
        try:
            yield f"{rel} [{mid}]", stamp, _as_utc(parsedate_to_datetime(stamp))
        except Exception:  # noqa: BLE001
            findings.append(
                Finding(
                    WARN,
                    "seed-stamp-unparsed",
                    f"{rel} [{mid}]",
                    f"Date header {stamp!r} could not be parsed — not checked against the clock",
                )
            )


def _chat_seed_stamps(path: Path, rel: str, findings: list[Finding]):
    """(where, raw stamp, parsed datetime) for every message in a chat_seed messages.json."""
    from coworker_bench.compiler.chat_seed import (
        ChatHistoryError,
        read_chat_history_file,
        seed_chat_sim,
    )

    try:
        msgs = read_chat_history_file(path)
    except ChatHistoryError as e:
        findings.append(Finding(WARN, "seed-chat-unreadable", rel, f"could not be read ({e}) — timestamps NOT checked"))
        return
    for i, m in enumerate(msgs, 1):
        stamp = (m or {}).get("created_date") if isinstance(m, dict) else None
        if not isinstance(stamp, str) or not stamp.strip():
            continue
        when = seed_chat_sim(stamp)
        if when is None:
            findings.append(
                Finding(
                    ERROR,
                    "seed-stamp-unparsed",
                    f"{rel} [msg {i}]",
                    f"created_date {stamp!r} does not match the compiler's wire format "
                    f"('Monday, July 20, 2026 at 09:05:00 AM UTC', or 'UTC-04:00' for a -04:00 clock), "
                    f"so the run views place it at the clock start",
                )
            )
            continue
        yield f"{rel} [msg {i}]", stamp, when


def _lint_seed_freshness(task: Task, task_dir: Path | None, findings: list[Finding]) -> None:
    """No seeded artifact may be dated after `clock.start_time`: the seed is the world at t=0, so a
    later stamp is a false claim the agent will act on. An ERROR, because no later edit makes it acceptable.

    Seed bytes are copied wholesale with no date filtering, so all seed mail is in the inbox at turn one
    and only its stamps are wrong; content meant to arrive during the day belongs in an event. To fix,
    shift every seed stamp back by one offset, not just the offenders, so each interval and reply order
    holds.

    Coverage is mail (`Date`) and chat (`created_date`) only; spreadsheet cells, PDFs and document prose
    are not read. Widen `_MAIL_SEED_SUFFIXES` and this note together."""
    if task_dir is None:
        return
    start_raw = _clock_field(task, "start_time")
    if start_raw is None:
        return
    start = sim_instant(start_raw)

    td = Path(task_dir)
    sources = []
    for root in ("seed_filesystem", "seed_appsdata/mail"):
        for suffix in _MAIL_SEED_SUFFIXES:
            for p in sorted(td.glob(f"{root}/**/*{suffix}")):
                sources.append((p, _mail_seed_stamps))
    from coworker_bench.compiler.chat_seed import iter_chat_history_files

    for _, p in iter_chat_history_files(td):
        sources.append((p, _chat_seed_stamps))

    for path, reader in sources:
        rel = str(path.relative_to(td))
        off_clock: set[str] = set()
        for where, raw, when in reader(path, rel, findings):
            if reader is _mail_seed_stamps and when.utcoffset() != start.utcoffset():
                off_clock.add(when.strftime("%z"))
            if when > start:
                findings.append(
                    Finding(
                        ERROR,
                        "seed-postdates-clock",
                        where,
                        f"dated {raw} — {_fmt_offset(when - start)} AFTER the world's clock start "
                        f"({start_raw}). The seeded world is the state at t=0, so the agent sees this "
                        f"from its first turn while the content claims to be from its own future. "
                        f"Re-date it to at or before the clock start, or deliver it as a timed event.",
                    )
                )
        if off_clock:
            findings.append(
                Finding(
                    WARN,
                    "seed-mail-offset",
                    rel,
                    f"Date headers carry offset {', '.join(sorted(off_clock))} but the clock starts at "
                    f"{start_raw}. Live mail is stamped in the clock's offset, so write seed Dates in it "
                    f"too, after checking each one is the intended instant.",
                )
            )


def lint_task(task: Task, task_dir: Path | None = None) -> list[Finding]:
    """Every static fairness finding for `task`."""
    findings: list[Finding] = []
    _lint_fair_because(task, findings)
    _lint_beat_horizon(task, findings)
    _lint_gold_beat_reachability(task, task_dir, findings)
    _lint_gold_dead_lanes(task, findings)
    _lint_chat_seed(task, task_dir, findings)
    _lint_seed_freshness(task, task_dir, findings)
    return findings


def lint_file(path: Path) -> list[Finding]:
    # The lint is inside the guard too, so a bug in it cannot abort a --sweep over the catalog.
    try:
        raw = json.loads(Path(path).read_text())
        task = parse_manifest(raw)
    except Exception as e:
        return [Finding(ERROR, "shape-invalid", Path(path).parent.name, f"{type(e).__name__}: {e}")]
    try:
        return lint_task(task, Path(path).parent)
    except Exception as e:  # noqa: BLE001 — a lint crash is a lint bug, reported as such
        return [
            Finding(
                ERROR,
                "lint-crashed",
                Path(path).parent.name,
                f"the fairness lint raised {type(e).__name__}: {e} — this is a bug in "
                f"fairness_lint.py, not necessarily a defect in the task",
            )
        ]

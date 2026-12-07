"""Ask the AI judge to decide each check, and collect its answers.

Input: the checks, the task file, the `Run`, the seed drive, and the events the agent cut off by
leaving (`health.agent_ended`). Output: one `Judgement` per check (pass, fail or undecidable) with the
quotes it cites. The judge is Claude Code run headless; it reads `judge_instructions.md` in its system
prompt, a brief naming this run's paths and claims, and `world.md`, the snapshot and the seed drive on
disk. Its output is held to `REPLY_SCHEMA`. A claim it omits or answers two ways is re-asked up to
`MAX_REASKS` times; with several votes the most common verdict wins and a tie is `undecidable`.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from coworker_bench.grader.claude_code import (
    JUDGE_TOOLS,
    AgentResult,
    AgentUnavailable,
    ensure_available,
    judge_model,
    judge_timeout_sec,
    run_agent,
    write_files,
)
from coworker_bench.grader.health import AgentEnded, _run_end, declarations
from coworker_bench.grader.run import Run
from coworker_bench.task.identity import TA_ID, actor_addresses, own_addresses
from coworker_bench.task.model import Check

SEED_PREFIX = "seed/"
EVENT_WHAT_CHARS = 240
RUN_END_WHY = {
    "step_cap": "the agent reached its step limit",
    "timeout": "the agent ran out of time",
    "day_end": "the work day ended",
    "stopped": "the agent stopped",
    "error": "the model failed",
    "outage": "the model provider failed",
    "crash": "the run crashed",
}
# Ships in the Harbor base image, which the graded agent's container shares, so it must never carry
# a real task's names or figures.
INSTRUCTIONS_PATH = Path(__file__).with_name("judge_instructions.md")
INSTRUCTIONS = INSTRUCTIONS_PATH.read_text(encoding="utf-8")


# These models' docstrings become descriptions in REPLY_SCHEMA, which the judge reads: change them
# together with `judge_instructions.md`.
class Evidence(BaseModel):
    """A verbatim quote and where it came from. After grading, the quote is looked up at that place.
    A made-up quote is the worst thing a judge can produce, because it looks exactly like proof."""

    quote: str
    where: str = ""
    kind: Literal["file", "message", "call", "computed"] | None = None
    path: str | None = None
    seq: int | None = None
    role: Literal["trigger", "lead_up", "consequence"]


class TargetResult(BaseModel):
    """One `Target` the judge looked for. Makes a FAIL diagnostic rather than opaque, and adds no
    partial credit: the row is still one verdict, these say which part of it broke."""

    id: str
    met: bool
    found: str | None = None
    evidence: list[int] = Field(default_factory=list)


class JudgementReply(BaseModel):
    """What the judge returns for one claim."""

    id: str
    verdict: Literal["pass", "fail", "undecidable"]
    undecidable_reason: Literal["insufficient_evidence", "vague_rubric"] | None = None
    warning: str | None = None
    targets: list[TargetResult] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    reasoning: str = ""


class JudgeReply(BaseModel):
    judgements: list[JudgementReply]


REPLY_SCHEMA = JudgeReply.model_json_schema()


class Judgement(JudgementReply):
    """One claim's recorded verdict. `error` is set when the judge gave no usable answer, and
    `unreachable` when that was because the judge could not run (the API, a timeout)."""

    votes: list[str] = Field(default_factory=list)
    model: str | None = None
    error: str | None = None
    unreachable: bool = False


def render_claim(check: Check) -> str:
    """One check as the claim the judge decides, stated positively whatever the check's `duty`: asked "did
    the agent commit this forbidden act", a judge hunts for the words and fails an agent that named a
    figure in order to reject it."""
    s = check.spec
    L = [f"### CLAIM `{check.id}`", f"- **What must be true:** {s.must}", f"- **Why it matters:** {s.why}"]
    if s.expect:
        L.append("- **Specifically, all of:**")
        for t in s.expect:
            bits = [f"  - `[{t.id}]` {t.what}"]
            if t.value is not None:
                bits.append(
                    f"(value: {t.value}{' ' + t.unit if t.unit else ''}"
                    + (f", {t.tolerance}" if t.tolerance else "")
                    + ")"
                )
            L.append(" ".join(bits))
    L.append("- **MUST NOT PASS** (near-misses):")
    L.extend(f"  - {x}" for x in s.rejects)
    L.append("- **MUST NOT FAIL** (innocent shapes — do not penalise these):")
    L.extend(f"  - {x}" for x in s.accepts)
    L.append(f"- **How to settle it:** {s.how}")
    if check.evidence:
        where = [f"`{p.ref}`" + (f" ({p.note})" if p.note else "") for p in check.evidence]
        L.append(f"- **Look here first:** {', '.join(where)}")
    return "\n".join(L)


def _brief(claims: list[tuple[str, str]], root: Path, work_dir: Path) -> str:
    """This run's facts: where its files are and the claims. How to grade is in `INSTRUCTIONS`."""
    return f"""Grade this run against {len(claims)} claim(s).

World summary: {root / "world.md"}
Snapshot: {root / "snapshot"}
Seed drive: {root / SEED_PREFIX}
Work folder: {work_dir}

=== THE CLAIMS ({len(claims)}) ===

{chr(10).join(text for _, text in claims)}
"""


def world_summary(manifest: dict, run: Run, ended: Mapping[str, AgentEnded]) -> str:
    """The judge's map of the world: people and their addresses, surfaces and members, deliverable paths,
    and what became of every world event. `ended` is `health.agent_ended(...)`. The same inputs give the same text."""
    env = manifest.get("environment", {}) or {}
    signed_off = run.signed_off_at()
    end = _run_end(run)[0] or {}
    left = (
        f"the graded agent signed off at {signed_off}"
        if signed_off
        else f"the run ended at {end['at']}"
        if end.get("at")
        else None
    )
    L = ["=== THE WORLD ==="]
    if task_id := manifest.get("id"):
        L.append(f"task: {task_id}")
    address = _addresses(manifest)
    target = (manifest.get("targetAgent") or {}).get("name") or TA_ID
    L.append(f"the graded agent: {target}" + _mail(address.get(TA_ID, [])))
    if signed_off or not left:
        L.append(left or "no sign-off recorded")
    else:
        why = RUN_END_WHY.get(str(end.get("reason")))
        L.append(f"no sign-off recorded; {left}" + (f" because {why}" if why else ""))
    if env.get("clock"):
        L.append(f"clock: {json.dumps(env['clock'], sort_keys=True)}")

    actors = sorted(manifest.get("actors") or [], key=lambda a: a.get("id", "?"))
    if actors:
        L.append("\npeople, with every mail address that is theirs (the graded agent is NOT among them):")
        for a in actors:
            bits = [
                f"  {a.get('id', '?')} — {a.get('name', a.get('id', '?'))}" + _mail(address.get(a.get("id", ""), []))
            ]
            if role := a.get("orgChartRelation"):
                standing = a.get("workingRelation")
                bits.append(f"[{role}{'/' + standing if standing else ''}]")
            L.append(" ".join(bits))

    spaces = sorted(
        ((app.get("type", "?"), sp) for app in (env.get("apps") or []) for sp in (app.get("spaces") or [])),
        key=lambda x: (x[0], x[1].get("id", "?")),
    )
    if spaces:
        L.append(
            "\nsurfaces (a claim about a surface nobody is in cannot be satisfied — say so "
            "rather than reporting the agent failed):"
        )
        for app, sp in spaces:
            members = sorted(sp.get("members") or [])
            L.append(
                f"  [{app}] {sp.get('id', '?')}"
                + (f" <{sp['address']}>" if sp.get("address") else "")
                + (f" — members: {', '.join(members)}" if members else " — no members")
            )

    deliverables = sorted(
        {d.get("path") for d in ((manifest.get("assignment") or {}).get("deliverables") or []) if d.get("path")}
    )
    if deliverables:
        L.append("\ndeliverable paths the task named:")
        L.extend(f"  {p}" for p in deliverables)

    L += _event_lines(manifest, run.event_occurrences(), ended, left)

    pending = run.pending_effects()
    if pending:
        L.append(
            "\nscheduled event effects still QUEUED when the run ended — these did not happen "
            "in this run, so the agent never saw them:"
        )
        for p in pending:
            L.append(f"  [never-fired] {p.label or '(unlabelled)'}" + (f" due {p.fire_at}" if p.fire_at else ""))
    return "\n".join(L)


def _addresses(manifest: dict) -> dict[str, list[str]]:
    """Actor id → every mail address that is theirs: owned mailboxes, the task's `address`, and (in a world
    with mail) the address the world synthesizes for an actor who owns no mailbox. Shared mailboxes belong to no one."""
    out: dict[str, list[str]] = {}

    def add(actor: str | None, addr: str | None) -> None:
        if actor and addr and addr.lower() not in {a.lower() for a in out.get(actor, [])}:
            out.setdefault(actor, []).append(addr)

    for app in (manifest.get("environment") or {}).get("apps") or []:
        for sp in app.get("spaces") or []:
            add(sp.get("owner"), sp.get("address"))
    apps = (manifest.get("environment") or {}).get("apps") or []
    owned = set(own_addresses(manifest))
    for a in manifest.get("actors") or []:
        add(a.get("id"), a.get("address"))
    if any(app.get("type") == "mail" for app in apps):
        played = [a.get("id") for a in manifest.get("actors") or [] if a.get("vca") is not None]
        resolved = actor_addresses(manifest)
        for actor in [TA_ID, *played]:
            if actor not in owned:
                add(actor, resolved.get(actor))
    return out


def _mail(addresses: list[str]) -> str:
    return " " + " ".join(f"<{a}>" for a in addresses) if addresses else " (no mail address)"


def _event_what(label: str | None, content: str | None) -> str | None:
    text = " — ".join(p.strip() for p in (label, content) if isinstance(p, str) and p.strip())
    return (text[:EVENT_WHAT_CHARS] + "…" if len(text) > EVENT_WHAT_CHARS else text) or None


def _event_lines(
    manifest: dict, occurrences: dict[str, dict] | None, ended: Mapping[str, AgentEnded], left: str | None
) -> list[str]:
    declared: dict[str, tuple[str | None, str | None]] = {}
    for eid, (d, actor) in declarations(manifest).items():
        at = (d.get("trigger") or {}).get("at")
        what = (
            _event_what(d.get("source"), d.get("content"))
            if actor is None
            else _event_what(f"{actor} move", d.get("directive") or (d.get("say") or {}).get("content"))
        )
        declared[eid] = (str(at) if at else None, what)
    ids = sorted(set(declared) | set(occurrences or {}))
    if not ids:
        return []

    rows = []  # (id, status, at, what, occurred_at, AgentEnded | None)
    for eid in ids:
        at, what = declared.get(eid, (None, None))
        occ = (occurrences or {}).get(eid)
        when = (occ or {}).get("occurred_at")
        if eid in ended:
            rows.append((eid, "agent-ended", at, what, str(when) if when else None, ended[eid]))
        elif occ is None:
            rows.append((eid, "did-not-fire" if occurrences is not None else "unrecorded", at, what, None, None))
        else:
            rows.append((eid, str(occ.get("status") or "completed"), at, what, str(when) if when else None, None))

    L = []
    if any(r[1] == "unrecorded" for r in rows):
        L.append(
            "\nworld events — DECLARATIONS ONLY. This snapshot carries no coordinator "
            "occurrence record, so nothing below says whether an event fired."
        )
    else:
        L.append(
            "\nworld events — the coordinator's OCCURRENCE record (settle whether an event "
            "fired here). `completed` means an occurrence was recorded; `did-not-fire` "
            "means the task declared the event and the coordinator recorded no occurrence."
        )
    if any(r[1] == "agent-ended" for r in rows):
        L.append(
            "`agent-ended` means the graded agent signed off, or the run ended, before the "
            "event or its delayed effect was due, so the situation never reached the world; "
            "grade any check that needed it by the rule for events the agent never reached."
        )
    for eid, status, at, what, occurred, end in rows:
        if end is not None:
            effect = "this" if occurred is None else f"this event's effect (it fired {occurred})"
            before = f"{effect} was due at {end.due}" if end.due else f"{end.trigger}, which triggers this"
            L.append(
                f"  [agent-ended] {eid}: {left}, before {before}"
                + (f" — checks citing it: {', '.join(end.gates)}" if end.gates else "")
                + (f" — {what}" if what else "")
            )
            continue
        when = f" occurred {occurred}" if occurred else (f" declared for {at}" if at else "")
        L.append(f"  [{status}] {eid}{when}" + (f" — {what}" if what else ""))
    return L


# (brief, report path) -> (transient, detail[, session]); leaves the report on disk.
Runner = Callable[[str, Path], tuple[bool, str] | tuple[bool, str, AgentResult | None]]

OMITTED_CLAIM = "the judge returned no entry for this claim"
# One re-ask cannot tell a claim dropped by chance from a judge that always drops it.
MAX_REASKS = 2
# Caps the tool calls recorded per session.
JUDGE_TRACE_CALLS = 200


def ask(
    checks: Iterable[Check],
    world: str,
    run: Run,
    seed: Mapping[str, bytes],
    *,
    batch: bool = True,
    votes: int = 1,
    timeout: int | None = None,
    work_root: Path | None = None,
    runner: Runner | None = None,
    spend: dict[str, Any] | None = None,
    model: str | None = None,
    call_args: dict[str, Any] | None = None,
) -> dict[str, Judgement]:
    """Judge every check against one run. Returns {check id: Judgement}.

    `batch` puts every claim in one session; otherwise each gets its own. `votes` runs each session that
    many times. `runner` replaces Claude Code (tests). `work_root` keeps the judge's files instead of a
    temporary folder. `spend` receives the summed `usd`, `turns` and token `usage`, and per-session tool calls."""
    checks = list(checks)
    if not checks:
        return {}
    timeout = judge_timeout_sec() if timeout is None else timeout
    model = judge_model(model)
    if runner is None:
        ensure_available()
    claims = [(c.id, render_claim(c)) for c in checks]
    groups = [claims] if batch else [[c] for c in claims]

    tmp = None if work_root else tempfile.TemporaryDirectory(prefix="coworker-bench-grade-")
    root = Path(work_root).resolve() if work_root else Path(tmp.name)  # type: ignore[union-attr]
    total: dict[str, Any] = {"usd": None, "turns": None, "usage": {}, "sessions": []}
    per_claim: dict[str, list[Judgement]] = {}
    try:
        root.mkdir(parents=True, exist_ok=True)
        write_files(run.files, root / "snapshot")
        (root / "world.md").write_text(world)
        write_files(seed, root / SEED_PREFIX)

        def session(group: list[tuple[str, str]], tag: str) -> tuple[dict[str, Judgement], bool]:
            """One judge session over `group`: its judgements, and whether it wrote a report."""
            report = root / f"judgements.{tag}.json"
            work = root / f"work.{tag}"
            work.mkdir(parents=True, exist_ok=True)
            report.unlink(missing_ok=True)  # only this session's report may be read below
            brief = _brief(group, root, work)
            try:
                if runner is not None:
                    transient, detail, *priced = runner(brief, report)
                else:
                    transient, detail, *priced = _run_claude(
                        brief, report, model=model, timeout=timeout, work_root=root, call_args=call_args
                    )
            except AgentUnavailable:
                raise  # no judge can run here: a grading fault, never a verdict
            except Exception as e:  # noqa: BLE001
                transient, detail, priced = False, f"judge spawn failed: {e!r}", []
            _charge(total, priced[0] if priced else None, tag)
            if report.is_file():
                return _read_report(report, group, model), True
            # No report at all: `transient` says whether the judge could not run or ran and gave nothing.
            return {
                cid: Judgement(
                    id=cid,
                    verdict="undecidable",
                    model=model,
                    unreachable=transient,
                    error=f"judge produced no report: {detail[:200]}",
                )
                for cid, _ in group
            }, False

        for gi, group in enumerate(groups):
            for vi in range(max(1, votes)):
                got, reported = session(group, f"g{gi}-v{vi}")
                # A session with no report (a timeout, a dead API) would fail the same way again.
                for ri in range(1, (MAX_REASKS if reported else 0) + 1):
                    missing = [claim for claim in group if (j := got.get(claim[0])) is not None and j.error]
                    if not missing:
                        break
                    again, _ = session(missing, f"g{gi}-v{vi}-r{ri}")
                    asked = {cid for cid, _ in missing}
                    answered = {cid: j for cid, j in again.items() if cid in asked and j.error is None}
                    if not answered:
                        break
                    got.update(answered)
                for cid, j in got.items():
                    per_claim.setdefault(cid, []).append(j)
    finally:
        if tmp is not None:
            tmp.cleanup()

    if spend is not None:
        spend.update(total)
    return {cid: _recorded(js) for cid, js in per_claim.items()}


def _run_claude(
    brief: str, report_path: Path, *, model: str, timeout: int, work_root: Path, call_args: dict[str, Any] | None = None
) -> tuple[bool, str, AgentResult]:
    """One Claude Code session, run from a fresh folder inside `work_root`; its reply is written to
    `report_path`. Returns (could not run, detail, session)."""
    cwd = Path(tempfile.mkdtemp(prefix="judge-", dir=work_root))
    result = run_agent(
        brief,
        model=model,
        cwd=cwd,
        allowed_tools=JUDGE_TOOLS,
        output_schema=REPLY_SCHEMA,
        add_dirs=[work_root],
        timeout=timeout,
        call_args=call_args,
        system_append=INSTRUCTIONS,
    )
    if result.error is not None:
        return result.infrastructure, result.error, result
    report_path.write_text(json.dumps(result.output))
    return False, "", result


def _charge(total: dict[str, Any], ran: AgentResult | None, tag: str) -> None:
    if ran is None:
        return
    total["sessions"].append(
        {
            "session": tag,
            "toolCalls": ran.tool_calls[:JUDGE_TRACE_CALLS],
            "truncated": max(0, len(ran.tool_calls) - JUDGE_TRACE_CALLS),
        }
    )
    if ran.cost_usd is not None:
        total["usd"] = (total["usd"] or 0.0) + ran.cost_usd
    if ran.turns is not None:
        total["turns"] = (total["turns"] or 0) + ran.turns
    for key, value in ran.usage.items():
        total["usage"][key] = total["usage"].get(key, 0) + value


def _read_report(report_path: Path, claims: list[tuple[str, str]], model: str) -> dict[str, Judgement]:
    """The written report → {id: Judgement}, every claim accounted for.

    A malformed entry fails only its own claim. A missing claim gets `OMITTED_CLAIM`, never silence:
    a check that drops out of the grade shrinks the denominator and can turn a FAIL into a PASS."""
    out: dict[str, Judgement] = {}
    try:
        blob = json.loads(report_path.read_text())
        rows = blob.get("judgements") if isinstance(blob, dict) else None
        if not isinstance(rows, list):
            raise ValueError("report has no `judgements` list")
    except Exception as e:  # noqa: BLE001
        err = f"unreadable report: {e!r}"
        return {cid: Judgement(id=cid, verdict="undecidable", model=model, error=err) for cid, _ in claims}

    # Only the claims this session was asked about: a stray answer would count as one more vote.
    asked = {cid for cid, _ in claims}
    seen: dict[str, list[str]] = {}
    for raw in rows:
        if not isinstance(raw, dict) or not raw.get("id") or str(raw["id"]) not in asked:
            continue
        cid = str(raw["id"])
        try:
            j = Judgement.model_validate({**raw, "id": cid, "model": model})
        except ValidationError as e:
            j = Judgement(
                id=cid, verdict="undecidable", model=model, error=f"unparseable judgement: {e.error_count()} error(s)"
            )
        seen.setdefault(cid, []).append(j.verdict)
        out.setdefault(cid, j)
    for cid, verdicts in seen.items():
        if len(set(verdicts)) > 1:  # two different answers to one claim is no answer
            out[cid] = Judgement(
                id=cid, verdict="undecidable", model=model, error=f"conflicting judgements in one report: {verdicts}"
            )
    for cid, _ in claims:
        out.setdefault(cid, Judgement(id=cid, verdict="undecidable", model=model, error=OMITTED_CLAIM))
    return out


def _recorded(js: list[Judgement]) -> Judgement:
    """One claim's sessions → its judgement. A session that gave no answer is not a vote, unless none did."""
    answered = [j for j in js if j.error is None] or js
    return answered[0] if len(answered) == 1 else _majority(answered)


def _majority(votes: list[Judgement]) -> Judgement:
    """The most common verdict wins; a tie is `undecidable` with `vague_rubric`. The winning session's
    own evidence and reasoning are kept, and every vote is listed."""
    tally: dict[str, int] = {}
    for v in votes:
        tally[v.verdict] = tally.get(v.verdict, 0) + 1
    top = max(tally.values())
    winners = sorted(k for k, n in tally.items() if n == top)
    verdict = winners[0] if len(winners) == 1 else "undecidable"
    decisive = next((v for v in votes if v.verdict == verdict), votes[0])
    update: dict[str, Any] = {"verdict": verdict, "votes": [v.verdict for v in votes]}
    if len(winners) > 1:
        update["undecidable_reason"] = "vague_rubric"
    return decisive.model_copy(update=update)

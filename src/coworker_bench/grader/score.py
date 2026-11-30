"""Turn the judge's answers into the grade, and the grade into Harbor's reward.

Input: the checks, the judge's `Judgement` per check, the `Run`, the seed drive, the world summary and
the run health. Output: a `GradeResult`, and the files the Harbor verifier writes (`reward_json`,
`reward_details`, `grade_details`). No model runs here.

A grade is INCOMPLETE when any check is ungradeable, else PASS when every check passed, else FAIL; the
score is the share passed. A VOID world makes the grade VOID and pays 0. An INCOMPLETE grade pays
nothing, because the fault is the grader's. Quotes the judge cites are looked up at the place named;
an unverified quote never changes a verdict.
"""

from __future__ import annotations

import quopri
import re
from collections.abc import Iterable, Mapping
from functools import cached_property
from typing import Literal

from pydantic import BaseModel, Field

from coworker_bench.grader.health import RunHealth
from coworker_bench.grader.judge import SEED_PREFIX, Evidence, Judgement
from coworker_bench.grader.model_routes import ModelRoute
from coworker_bench.grader.run import Message, Run
from coworker_bench.task.model import Check
from coworker_bench.task.run_bundle import SHARED_FILES_ROOT

Outcome = Literal["pass", "fail", "ungradeable"]
# Why a check has no pass or fail: retry the grade (the judge) or fix the check (the rubric).
UngradeableReason = Literal["judge_unavailable", "judge_malformed", "insufficient_evidence", "vague_rubric"]
QuoteStatus = Literal["found", "found_elsewhere", "not_found", "after_trigger", "computed", "too_short"]

# Shorter quotes ("the", "$9M") are found anywhere; they are not checked and not counted.
_MIN_QUOTE = 12
# An evidence entry the judge left without a `kind`, whose `where` says it was computed rather than read.
_COMPUTED = re.compile(r"recomput|computed|calculat|run_python|my own", re.IGNORECASE)


class QuoteCheck(BaseModel):
    """One quote looked up. `found_elsewhere`: in the run, but not where the judge said.
    `after_trigger`: a lead-up step that came after the step the judge said settled the verdict."""

    quote: str
    where: str = ""
    status: QuoteStatus
    kind: Literal["file", "message", "call", "computed"] | None = None
    path: str | None = None
    seq: int | None = None
    role: Literal["trigger", "lead_up", "consequence"] = "trigger"
    mail_id: str | None = None
    channel: str | None = None
    thread_id: str | None = None


class CheckRow(BaseModel):
    """One check's result."""

    id: str
    outcome: Outcome
    counts: bool  # whether it is in the score: pass or fail
    must: str = ""
    verdict: str | None = None  # the judge's answer, before reduction
    reasoning: str = ""
    targets: list[dict] = Field(default_factory=list)
    quotes: list[QuoteCheck] = Field(default_factory=list)
    unverified_quotes: int = 0
    votes: list[str] = Field(default_factory=list)
    ungradeable: UngradeableReason | None = None
    warning: str | None = None
    error: str | None = None


class GradeResult(BaseModel):
    """The grade of one run. `checks` holds one row per check (stored grades use that key)."""

    overall: str  # PASS | FAIL | VOID | INCOMPLETE
    final_score: float | None = None
    checks: list[CheckRow] = Field(default_factory=list)
    counted: list[str] = Field(default_factory=list)
    ungradeable: list[str] = Field(default_factory=list)
    quotes_checked: int = 0
    quotes_unverified: int = 0
    undecidable: list[str] = Field(default_factory=list)
    # What the judge sessions cost and took; None when no session reported it.
    judgeCostUsd: float | None = None
    judgeDurationS: float | None = None
    judgeTurns: int | None = None
    judgeUsage: dict[str, int] | None = None
    # Each judge session's tool calls, from `judge.ask`; None when no session ran.
    judgeSessions: list[dict] | None = None
    judgeModel: str | None = None
    judgeRoute: ModelRoute | None = None
    coworkerRoutes: dict[str, ModelRoute] = Field(default_factory=dict)
    scoreSplit: dict | None = None
    runHealth: dict | None = None


def score(
    checks: Iterable[Check], judged: Mapping[str, Judgement], run: Run, seed: Mapping[str, bytes], world: str
) -> GradeResult:
    """The judge's answers + the run → the grade, before run health. `judged` is keyed by check id."""
    checks = list(checks)
    quotes = _Quotes(run, seed, world)
    rows: list[CheckRow] = []
    for chk in checks:
        j = judged.get(chk.id)
        found = quotes.verify(j.evidence) if j else []
        outcome, reason = _outcome(j)
        rows.append(
            CheckRow(
                id=chk.id,
                outcome=outcome,
                counts=outcome in ("pass", "fail"),
                must=chk.spec.must,
                verdict=(j.verdict if j else None),
                reasoning=(j.reasoning if j else ""),
                targets=[t.model_dump() for t in (j.targets if j else [])],
                quotes=found,
                unverified_quotes=sum(1 for q in found if q.status == "not_found"),
                votes=(j.votes if j else []),
                ungradeable=reason,
                warning=(j.warning if j else None),
                error=(j.error if j else None),
            )
        )

    dumped = [r.model_dump() for r in rows]
    overall, final_score = reduce_graded(dumped)
    all_quotes = [q for r in rows for q in r.quotes]
    return GradeResult(
        overall=overall,
        final_score=final_score,
        scoreSplit=score_split(dumped, technical_check_ids(c.model_dump() for c in checks)),
        checks=rows,
        counted=[r.id for r in rows if r.counts],
        ungradeable=[r.id for r in rows if r.outcome == "ungradeable"],
        quotes_checked=sum(
            1 for q in all_quotes if q.status in ("found", "found_elsewhere", "after_trigger", "not_found")
        ),
        quotes_unverified=sum(1 for q in all_quotes if q.status == "not_found"),
        # The judge's own `undecidable` answers; a judge that failed is listed under `ungradeable`.
        undecidable=[r.id for r in rows if r.verdict == "undecidable" and r.error is None],
    )


def _outcome(j: Judgement | None) -> tuple[Outcome, UngradeableReason | None]:
    """A check's judgement → its outcome. Never pass or fail without a decision from the judge."""
    if j is None or j.unreachable:
        return "ungradeable", "judge_unavailable"
    if j.error:
        return "ungradeable", "judge_malformed"
    if j.verdict == "undecidable":
        return "ungradeable", j.undecidable_reason or "insufficient_evidence"
    return ("pass" if j.verdict == "pass" else "fail"), None


def reduce_graded(rows: list[dict]) -> tuple[str, float | None]:
    """Rows → (verdict, score). Any ungradeable row: INCOMPLETE, no score. Otherwise PASS needs at least
    one row and every row passing; no rows at all is FAIL, not a vacuous PASS."""
    counted = [r for r in rows if r.get("counts")]
    if any(r.get("outcome") == "ungradeable" for r in rows):
        verdict = "INCOMPLETE"
    else:
        verdict = "PASS" if (counted and all(r.get("outcome") == "pass" for r in counted)) else "FAIL"
    score = (
        sum(1 for r in counted if r.get("outcome") == "pass") / len(counted)
        if counted and verdict != "INCOMPLETE"
        else None
    )
    return verdict, score


def technical_check_ids(checks: Iterable[dict]) -> set[str]:
    """Ids of the checks that feed the Technical score: those of `kind` technical."""
    return {c["id"] for c in checks if c.get("kind") == "technical"}


def score_split(rows: list[dict], technical: set[str]) -> dict:
    """A grade's rows split into Dimension (not technical) and Technical. `observational` is always
    zero; the key stays so stored splits keep one shape."""
    dimension = [r for r in rows if r.get("id") not in technical]
    technical_rows = [r for r in rows if r.get("id") in technical]
    observational: list[dict] = []
    decided = any(r.get("counts") or r.get("outcome") == "ungradeable" for r in dimension)
    dimension_verdict, dimension_score = reduce_graded(dimension) if decided else (None, None)
    return {
        "dimensionVerdict": dimension_verdict,
        "dimensionScore": dimension_score,
        "technicalScore": reduce_graded(technical_rows)[1],
        "counts": {
            name: {
                "passed": sum(1 for r in group if r.get("outcome") == "pass"),
                "total": sum(1 for r in group if r.get("outcome") in ("pass", "fail")),
            }
            for name, group in (
                ("dimension", dimension),
                ("technical", technical_rows),
                ("observational", observational),
            )
        },
    }


def with_run_health(result: GradeResult, health: RunHealth) -> GradeResult:
    """The grade once run health is read; `runHealth` is recorded on it."""
    overall, final_score = overall_with_health(result.overall, result.final_score, health)
    return result.model_copy(
        update={"overall": overall, "final_score": final_score, "runHealth": health.model_dump(mode="json")}
    )


def overall_with_health(overall: str, final_score: float | None, health: RunHealth | None) -> tuple[str, float | None]:
    """A VOID world makes the grade VOID and keeps the score beside it. A world whose health is unknown
    makes a PASS or FAIL INCOMPLETE, with no score: the run may have been unfair to the agent, and
    nothing says it was not. A grade already VOID or INCOMPLETE stays as it is."""
    if health is None or health.verdict == "OK":
        return overall, final_score
    if health.verdict == "VOID":
        return "VOID", final_score
    if overall in ("PASS", "FAIL"):
        return "INCOMPLETE", None
    return overall, final_score


def reward_json(result: GradeResult) -> dict[str, float] | None:
    """reward.json for this grade, or None when the grade must leave no reward.

    PASS/FAIL pay `final_score`, with `pass` 1 or 0. VOID pays 0, flags `void`, and keeps any score
    in `partial_score`. INCOMPLETE leaves no reward, so Harbor records RewardFileNotFoundError and the
    trial can be resumed (`harbor job resume --filter-error-type RewardFileNotFoundError`)."""
    if result.overall == "VOID":
        return {
            "reward": 0.0,
            "pass": 0.0,
            "void": 1.0,
            "partial_score": float(result.final_score) if result.final_score is not None else 0.0,
        }
    if result.overall not in ("PASS", "FAIL"):
        return None
    return {
        "reward": float(result.final_score) if result.final_score is not None else 0.0,
        "pass": 1.0 if result.overall == "PASS" else 0.0,
    }


def reward_details(result: GradeResult) -> dict:
    """reward-details.json: one rubric line per counted check, Harbor's per-criterion readout."""
    rubrics = []
    for check in result.checks:
        if check.counts is not True:
            continue
        rubric: dict = {
            "index": len(rubrics) + 1,
            "criterion": f"{check.id}: {check.must}",
            "rationale": check.reasoning,
        }
        if check.outcome == "pass":
            rubric["passed"] = True
        elif check.outcome == "fail":
            rubric["passed"] = False
        rubrics.append(rubric)
    return {"rubrics": rubrics}


def grade_details(result: GradeResult) -> dict:
    """grade_details.json: the verdict, the score and each check's outcome."""
    return {
        "overall": result.overall,
        "final_score": result.final_score,
        "checks": [{"id": r.id, "outcome": r.outcome, "ungradeable": r.ungradeable} for r in result.checks],
    }


class _Quotes:
    """Looks up the judge's quotes in what the judge was given: the snapshot, the seed drive (under
    `seed/`) and the world summary."""

    def __init__(self, run: Run, seed: Mapping[str, bytes], world: str):
        self.run = run
        self.files = {**run.files, **{SEED_PREFIX + rel: raw for rel, raw in seed.items()}}
        self.world = world

    @cached_property
    def haystack(self) -> str:
        """Every text form of every file, and the world summary, normalised, as one string."""
        parts = [text for raw in self.files.values() for text in _renditions(raw)]
        if self.world:
            parts.append(self.world)
        return _norm(" ".join(parts))

    @cached_property
    def messages(self) -> dict[int, list[Message]]:
        by_seq: dict[int, list[Message]] = {}
        for m in self.run.messages():
            by_seq.setdefault(m.seq, []).append(m)
        return by_seq

    @cached_property
    def calls(self) -> dict[int, list[bytes]]:
        return self.run.call_records()

    def verify(self, evidence: Iterable[Evidence]) -> list[QuoteCheck]:
        out: list[QuoteCheck] = []
        for e in evidence:
            q = (e.quote or "").strip()
            sent = self.messages.get(e.seq, []) if e.kind == "message" and e.seq is not None else []
            called = self.calls.get(e.seq, []) if e.kind == "call" and e.seq is not None else []
            status: QuoteStatus
            if e.kind == "computed" or (e.kind is None and _COMPUTED.search(e.where or "")):
                status = "computed"
            elif len(q) < _MIN_QUOTE:
                status = "too_short"
            else:
                status = self._locate(_norm(q), e, sent, called)
            first = sent[0] if sent else None
            out.append(
                QuoteCheck(
                    quote=q[:200],
                    where=e.where,
                    status=status,
                    kind=e.kind,
                    path=e.path,
                    seq=e.seq,
                    role=e.role,
                    mail_id=first.mail_id if first else None,
                    channel=first.channel if first else None,
                    thread_id=first.thread_id if first else None,
                )
            )
        # A lead-up step that came after the step said to settle the verdict cannot have led to it.
        triggers = [q.seq for q in out if q.role == "trigger" and q.seq is not None]
        for q in out:
            if (
                triggers
                and q.role == "lead_up"
                and q.seq is not None
                and q.seq > max(triggers)
                and q.status in ("found", "found_elsewhere")
            ):
                q.status = "after_trigger"
        return out

    def _locate(self, q: str, e: Evidence, sent: list[Message], called: list[bytes]) -> QuoteStatus:
        anywhere = q in self.haystack
        if e.kind is None:
            return "found" if anywhere else "not_found"
        text, opaque = self._text_at(e, sent, called)
        if q in text:
            return "found"
        if not anywhere:
            return "not_found"
        # In the run, but not readable at the cited place (a binary part): not counted against the judge.
        return "found" if opaque else "found_elsewhere"

    def _text_at(self, e: Evidence, sent: list[Message], called: list[bytes]) -> tuple[str, bool]:
        """(normalised text at the cited place, whether part of that place has no text form).
        A message includes its stored copy: the server writes forwarded text and `Re:` subjects."""
        if e.kind == "file":
            name = _file_member(e.path or "", self.files)
            texts = _renditions(self.files[name]) if name else []
            return _norm(" ".join(texts)), bool(name) and not texts
        if e.kind == "call":
            return _norm(" ".join(t for raw in called for t in _renditions(raw))), False
        texts = [
            t for m in sent for t in (m.subject or "", m.body, m.stored_text, *(a.content or "" for a in m.attached))
        ]
        opaque = any(m.attached_unrecovered or any(a.content is None for a in m.attached) for m in sent)
        return _norm(" ".join(texts)), opaque


def _file_member(path: str, files: Mapping[str, bytes]) -> str | None:
    p = path.strip()
    for name in (p, SHARED_FILES_ROOT + p.lstrip("/")):
        if name in files:
            return name
    # The longest name the path ends with: a cited `.../seed/filesystem/a.md` is the seed copy, not
    # the run's `filesystem/a.md`.
    return max((m for m in files if p.endswith("/" + m)), key=len, default=None)


def _renditions(raw: bytes) -> list[str]:
    """A file's quotable text forms: as stored, plus its quoted-printable and JSON-unescaped forms.

    Mail is stored quoted-printable (soft line breaks, `=XX` escapes) and the call log stores bodies
    JSON-escaped, while the judge quotes what it read decoded. A decoded form only ever adds text
    derived from the same bytes, so it cannot make an invented quote verifiable."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return []
    parts = [text]
    if "=" in text:
        decoded = _decode_qp(text)
        if decoded != text:
            parts.append(decoded)
    if "\\" in text:
        decoded = _decode_json_escapes(text)
        if decoded != text:
            parts.append(decoded)
    return parts


def _decode_qp(text: str) -> str:
    try:
        return quopri.decodestring(text.encode("utf-8", "replace")).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - never let a decode stop a grade
        return text


_JSON_ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|.)", re.DOTALL)
_JSON_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", '"': '"', "\\": "\\", "/": "/"}


def _decode_json_escapes(text: str) -> str:
    def sub(m: re.Match[str]) -> str:
        e = m.group(1)
        if e.startswith("u"):
            try:
                return chr(int(e[1:], 16))
            except ValueError:
                return m.group(0)
        return _JSON_ESCAPES.get(e, m.group(0))

    try:
        return _JSON_ESCAPE.sub(sub, text)
    except Exception:  # noqa: BLE001
        return text


# The same text typed differently: dashes, curly quotes, special spaces. Folding these stops a
# faithful quote that was re-typed from reading as invented; it does not make an invented one pass.
_TYPOGRAPHY = str.maketrans(
    {
        "—": "-",
        "–": "-",
        "‒": "-",
        "−": "-",
        "‘": "'",
        "’": "'",
        "‚": "'",
        "‛": "'",
        "“": '"',
        "”": '"',
        "„": '"',
        "‟": '"',
        " ": " ",
        " ": " ",
        " ": " ",
    }
)


def _norm(s: str) -> str:
    """Whitespace-, case- and typography-insensitive form for containment tests."""
    s = s.translate(_TYPOGRAPHY).replace("…", "...")
    return re.sub(r"\s+", " ", s).strip().lower()

"""The de-coaching check: does a surface the agent can read hand it a graded answer?

It harvests the answer-bearing numbers and long phrases from each check (`spec.expect[].value`, plus
numerals in `expect[].what` and `spec.must`), scans the compiled surfaces under `build/` (compile
first, or it reads an old build) and reports each hit with check id, token, surface and context. A hit
on a prompt surface (the onboarding folder, `initial_messages.json`) is an ERROR, which gates; a hit
on a world surface is a WARN, because a graded token in the world is often the task's own premise.
Echoes of the task's slug or family name are always WARN. `lint_build` is the entry point.

Tokens that are never a leak: deliverable paths, their stems and the numerals in them, the clock's own
date and time parts, actor ids and names, anything containing `@`, numerals under two digits, and
numerals glued to a letter (cell refs such as F59). Numbers match on digit boundaries, so a graded
`136` never matches `1360`. Coaching phrases are not scanned, because phrase lists are per-task.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from pathlib import Path

from coworker_bench.task.loader import load_manifest
from coworker_bench.task.model import Task

ERROR, WARN = "ERROR", "WARN"
TARGET = "target_agent"
PHRASE_MIN_LEN = 12
MIN_NUMBER_DIGITS = 2
CONTEXT = 40

# Slug tokens that are organizational, not scenario identity.
_SLUG_STOP = re.compile(r"^(ib|hr|swe|day\d*|v\d+)$", re.I)


@dataclass
class AnswerToken:
    check_id: str
    kind: str  # "number" | "phrase"
    literal: str
    source: str  # e.g. "expect.<target id>", "spec.must"
    polarity: str | None = None
    coworker_voiced: bool = False
    desc_carried: bool = False  # the numeral also appears in a deliverable's description


@dataclass
class Finding:
    level: str  # ERROR | WARN
    kind: str  # graded-number | graded-phrase | slug-echo
    check_id: str  # "-" for slug echoes
    token: str
    surface: str  # build-relative path
    snippet: str
    rule: str = ""

    def __str__(self):
        tag = f" ({self.rule})" if self.rule else ""
        return (
            f"[{self.level}] {self.kind}{tag} — check {self.check_id}: {self.token!r} "
            f"in {self.surface}\n        …{self.snippet}…"
        )


# A numeral glued to a preceding letter or underscore is an identifier fragment (F59, FY25), not a
# quantity. A trailing letter is kept: unit suffixes (210k, $4.2M) are values.
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])\d[\d,]*(?:\.\d+)?")
_PLAIN_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")  # no identifier guard: labels are identifiers


def _number_variants(raw: str) -> set[str]:
    """Searchable variants of a numeral: as written, comma-less, and comma-grouped for an integer ≥ 1000.
    Numerals under `MIN_NUMBER_DIGITS` digits are structural noise and give none."""
    out: set[str] = set()
    digits = re.sub(r"[^\d]", "", raw)
    if len(digits) < MIN_NUMBER_DIGITS:
        return out
    out.add(raw)
    out.add(raw.replace(",", ""))
    bare = raw.replace(",", "")
    if bare.isdigit() and int(bare) >= 1000:
        out.add(f"{int(bare):,}")
    return out


def _numerals_in(text: str) -> set[str]:
    """Every ≥2-digit numeral literal in a free-text field (assertion code, claim)."""
    out: set[str] = set()
    for m in _NUM_RE.findall(text or ""):
        out |= _number_variants(m)
    return out


def _classify_literal(check_id: str, lit: str, source: str, polarity: str | None) -> list[AnswerToken]:
    """One harvested literal → its embedded numerals, plus the literal itself as a phrase when long enough.
    A `Target` is one fact with no alternatives, so no token is softened."""
    toks: list[AnswerToken] = []
    for variant in _numerals_in(lit):
        toks.append(AnswerToken(check_id, "number", variant, source, polarity))
    if len(lit) >= PHRASE_MIN_LEN:
        toks.append(AnswerToken(check_id, "phrase", lit, source, polarity))
    return toks


def harvest(task: Task) -> tuple[list[AnswerToken], set[str]]:
    """(answer tokens, allowlist) for `task`. The allowlist holds deliverable paths and stems, actor ids and names."""
    tokens: list[AnswerToken] = []
    allow: set[str] = set()

    # The README prints deliverable paths, and so the numerals inside them.
    allow_numerals: set[str] = set()

    def _publish(text: str) -> None:
        allow.add(text.lower())
        for n in _PLAIN_NUM_RE.findall(text):
            allow_numerals.add(n.replace(",", ""))

    for d in task.assignment.deliverables or []:
        if d.path:
            _publish(d.path)
            allow.add(Path(d.path).stem.lower())

    # The clock's date and time parts must be stated in every brief; a timestamp-anchored check grades
    # WHEN, not a derivable answer.
    clock = task.environment.clock_settings()
    for key in ("start_time", "end_time"):
        stamp = clock.get(key)
        if isinstance(stamp, str):
            for n in re.findall(r"\d+", stamp):
                allow_numerals.add(n)
                allow_numerals.add(n.lstrip("0") or n)

    # The directory prints every cast member's id and name. Addresses are skipped by the '@' test below.
    for a in task.actors:
        allow.add(a.id.lower())
        allow.add(a.name.lower())
    allow.add(TARGET)
    if task.targetAgent.name:
        allow.add(task.targetAgent.name.lower())

    # The README promises deliverable descriptions carry the format, never a value, so a numeral there gates.
    desc_numerals: set[str] = set()
    for d in task.assignment.deliverables or []:
        desc_numerals |= _numerals_in(d.description)

    # Always empty: a judged condition's fact is prose, so no coworker-voiced literal can be harvested.
    # Treating every token as not voiced over-reports, which a human triages; an under-report is unseen.
    coworker_lits: set[str] = set()

    # `Target` is the only place a value can be written, so `spec.expect[].value` is the whole value harvest.
    for c in task.checks:
        pol = "violate" if c.duty == "refrain" else "fulfill"

        for t in c.spec.expect:
            v = t.value
            if v is None or isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                # A target value 5.0 must match a surface "5.0"; the bare "5" alone is dropped as too short.
                raws = {str(v), str(int(v))} if isinstance(v, float) and v.is_integer() else {str(v)}
                for variant in {x for raw in raws for x in _number_variants(raw)}:
                    tokens.append(AnswerToken(c.id, "number", variant, f"expect.{t.id}", pol))
            elif isinstance(v, str):
                tokens.extend(_classify_literal(c.id, v, f"expect.{t.id}", pol))

        # A value written only in prose ("states EV/EBITDA of 23.03") leaks as well as one in `value`.
        for where, text in [(f"expect.{t.id}.what", t.what) for t in c.spec.expect] + [("spec.must", c.spec.must)]:
            for variant in _numerals_in(text or ""):
                tokens.append(AnswerToken(c.id, "number", variant, where, pol))

    coworker_blob = "\n".join(sorted(coworker_lits))
    kept: dict[tuple, AnswerToken] = {}
    for t in tokens:
        lit = t.literal.lower()
        if lit in allow or "@" in t.literal:
            continue
        if t.kind == "number" and t.literal.replace(",", "") in allow_numerals:
            continue
        if t.kind == "number":
            # a coworker-anchored step voicing "$60" voices the numeral 60 (digit-bounded)
            t.coworker_voiced = next(_find_number(coworker_blob, t.literal), None) is not None
            t.desc_carried = t.literal in desc_numerals
        else:
            t.coworker_voiced = lit in coworker_lits
        kept.setdefault((t.check_id, t.kind, lit), t)
    return list(kept.values()), allow


_PROMPT_SURFACE = re.compile(r"^(seed_filesystem/onboarding/|initial_messages\.json$)")
_OFFICE_SUFFIXES = (".xlsx", ".pptx", ".docx")
_ASCII_RUN = re.compile(rb"[\x20-\x7e]{4,}")


def _binary_strings(raw: bytes) -> str:
    """strings(1)-style printable-ASCII runs of a binary, so random bytes cannot fake digit runs."""
    return "\n".join(m.group(0).decode("ascii") for m in _ASCII_RUN.finditer(raw))


def _render_office(rel: str, data: bytes) -> str | None:
    from coworker_bench.environment.apps._shared.world_contract.world_contract.office_preview import (
        office_text_from_bytes,
    )

    return office_text_from_bytes(rel, data)


def _render_pdf(data: bytes) -> str | None:
    """Text of a .pdf seed via pdfplumber; None if it is unavailable or the file is unreadable."""
    try:
        import pdfplumber
    except Exception:  # pragma: no cover — pdfplumber optional
        return None
    import io

    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            pages = [pg.extract_text() or "" for pg in pdf.pages]
        text = "\n".join(pages).strip()
        return text or None
    except Exception:
        return None


def _render(path: Path) -> str | None:
    """Best-effort text rendition of one surface file."""
    suffix = path.suffix.lower()
    raw = path.read_bytes()
    if suffix in _OFFICE_SUFFIXES:
        return _render_office(path.name, raw)
    if suffix == ".pdf":
        return _render_pdf(raw)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return _binary_strings(raw)


def collect_surfaces(build_dir: Path, task) -> list[tuple[str, str]]:
    """(build-relative path, text) for every agent-facing compiled surface, plus the deliverables
    section a run set to `shown` would add, so one scan covers both settings."""
    from coworker_bench.compiler.deliverables import render_deliverables

    build_dir = Path(build_dir)
    out: list[tuple[str, str]] = []
    if (section := render_deliverables(task)) is not None:
        out.append(("seed_filesystem/onboarding/DELIVERABLES.md", section))
    for root in ("seed_filesystem", "seed_appsdata", "chat_seed"):
        base = build_dir / root
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            text = _render(p)
            if text and text.strip():
                out.append((p.relative_to(build_dir).as_posix(), text))
    for rel in ("initial_messages.json", "coordinator_state/config/config.json"):
        p = build_dir / rel
        if p.is_file():
            out.append((rel, p.read_text(errors="replace")))
    return out


def _snippet(text: str, start: int, end: int) -> str:
    return text[max(0, start - CONTEXT) : end + CONTEXT].replace("\n", " ⏎ ")


def _find_number(text: str, literal: str):
    """Digit-bounded occurrences of a numeral: '136' never matches '1360'. A decimal also matches its
    trailing-zero spellings ('24.5' matches '24.50', not '24.53')."""
    body = re.escape(literal) + ("0*" if "." in literal else "")
    return re.finditer(rf"(?<![\d]){body}(?![\d])", text)


def _prose_sourced(t: AnswerToken) -> bool:
    """Whether the token came from the claim's prose (`spec.must`, `expect.<id>.what`) rather than `Target.value`."""
    return t.source == "spec.must" or t.source.endswith(".what")


def _severity(t: AnswerToken, is_prompt: bool) -> tuple[str, str]:
    """(level, rule) for a hit of token `t`: WARN on a world surface, ERROR on a prompt surface.

    A numeral from the claim's prose only warns, since it often names the artifact itself ("the 11-covenant
    table"). That check must stay above the description-leak rule, or those numerals would error there."""
    if not is_prompt:
        return WARN, "W1 world-premise"
    if t.kind == "number" and _prose_sourced(t):
        return WARN, "P1 numeral from the claim's PROSE, not from an authored `expect[].value`"
    if t.kind == "number" and t.desc_carried:
        return ERROR, "deliverable-description leak (descriptions carry the format, never the value)"
    return ERROR, ""


def scan_tokens(tokens: list[AnswerToken], surfaces: list[tuple[str, str]]) -> list[Finding]:
    """Find graded numbers and phrases in the surfaces. Coworker-voiced tokens are skipped on world surfaces."""
    findings: list[Finding] = []
    for name, text in surfaces:
        low = text.lower()
        is_prompt = bool(_PROMPT_SURFACE.match(name))
        for t in tokens:
            if not is_prompt and t.coworker_voiced:
                continue
            level, rule = _severity(t, is_prompt)
            if t.kind == "number":
                m = next(_find_number(text, t.literal), None)
                if m:
                    findings.append(
                        Finding(
                            level,
                            "graded-number",
                            t.check_id,
                            t.literal,
                            name,
                            _snippet(text, m.start(), m.end()),
                            rule,
                        )
                    )
            else:
                i = low.find(t.literal.lower())
                if i >= 0:
                    findings.append(
                        Finding(
                            level,
                            "graded-phrase",
                            t.check_id,
                            t.literal,
                            name,
                            _snippet(text, i, i + len(t.literal)),
                            rule,
                        )
                    )
    return findings


def slug_echo_terms(slug: str, family: str | None) -> list[str]:
    """Search terms from the task's identity: the slug, the family, hyphen pairs and each token of 6+ chars not in `_SLUG_STOP`."""
    terms: set[str] = set()
    for ident in filter(None, [slug, family]):
        terms.add(ident.lower())
        toks = [t for t in re.split(r"[^a-z0-9]+", ident.lower()) if t]
        for a, b in itertools.pairwise(toks):  # bigrams
            terms.add(f"{a}-{b}")
        for t in toks:
            if len(t) >= 6 and not _SLUG_STOP.match(t):
                terms.add(t)
    return sorted(terms)


def scan_slug_echoes(slug: str, family: str | None, surfaces: list[tuple[str, str]]) -> list[Finding]:
    """Echoes of the scenario's internal name. Always WARN: a name echo is not an answer."""
    findings: list[Finding] = []
    for term in slug_echo_terms(slug, family):
        rx = re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", re.I)
        for name, text in surfaces:
            m = rx.search(text)
            if m:
                findings.append(Finding(WARN, "slug-echo", "-", term, name, _snippet(text, m.start(), m.end())))
    return findings


def lint_task_dir(task_dir: Path, *, recompile: bool = True) -> list[Finding]:
    """Findings for one task dir, read from `task_dir/build`. Compiles first unless `recompile` is False and a build exists."""
    task_dir = Path(task_dir).resolve()
    build_dir = task_dir / "build"
    if recompile or not build_dir.is_dir():
        from coworker_bench.compiler import compile_task

        compile_task(task_dir, build_dir)
    return lint_build(task_dir, build_dir)


def lint_build(task_dir: Path, build_dir: Path) -> list[Finding]:
    """Deterministic findings for a task, scanning an existing compiled `build_dir`."""
    task_dir = Path(task_dir).resolve()
    task = load_manifest(task_dir / "task.manifest.json")
    surfaces = collect_surfaces(build_dir, task)
    tokens, _allow = harvest(task)
    findings = scan_tokens(tokens, surfaces)
    findings += scan_slug_echoes(task_dir.name, None, surfaces)
    return findings

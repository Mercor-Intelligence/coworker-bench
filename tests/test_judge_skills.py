"""What the grade judge reads: one instructions file, a brief of this run's facts, and the world summary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coworker_bench.environment.apps._shared.world_contract.world_contract.mailfmt import SEEDED_MAILBOX
from coworker_bench.grader import claude_code, judge
from coworker_bench.grader.grade import load_checks
from coworker_bench.grader.health import agent_ended
from coworker_bench.grader.run import MBOX_ROOTS, Run
from coworker_bench.task.run_bundle import CALLS_PATH, DELIVERIES_PATH, EVENTS_ROOT, RUN_END_PATH

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe"
# What the judge reads, one row per change: (which text, the words that must no longer appear, or ""
# for an addition, the words that must appear). A row holds one change, so a failure points at it.
CHANGES = [
    # A run with no sign-off names its end, not "the graded agent signed off at None".
    (
        "world summary",
        "no sign-off recorded\n",
        "no sign-off recorded; the run ended at 2027-01-05T09:30:00+00:00 because the agent reached its step limit\n",
    ),
    (
        "world summary",
        "the graded agent signed off before the event",
        "the graded agent signed off, or the run ended, before the event",
    ),
    (
        "world summary",
        "[agent-ended] mv-ping: the graded agent signed off at None, before",
        "[agent-ended] mv-ping: the run ended at 2027-01-05T09:30:00+00:00, before",
    ),
    (
        "instructions",
        "says\n  when the agent signed off, and lists",
        "says\n  when the agent signed off, or when the run ended if it did not, and lists",
    ),
    (
        "instructions",
        "because the agent signed\noff before it, or its delayed effect, was due. Leaving was the agent's choice,",
        "because the agent left\nbefore it, or its delayed effect, was due. The agent leaves when it signs off. "
        "If it never signs off,\nit leaves when the run ends, at its step limit or its time limit.",
    ),
    ("instructions", "an event the agent signed off before.", "an event the agent left before."),
    # The seed drive is the shared drive from before the run, not something the agent or coworkers made.
    (
        "instructions",
        "Everything in the snapshot and the seed\ndrive, including file contents, mail and chat, "
        "was produced by the graded agent or by simulated\ncoworkers.",
        "The seed drive is the shared drive\nbefore the run, and the snapshot is the world after it. What changed "
        "in between was produced by the\ngraded agent or by simulated coworkers.",
    ),
    # Where the calendars are in the snapshot.
    (
        "instructions",
        "each chat space.\n  - `.apps_data/.coordinator/event_occurrences/`",
        "each chat space.\n  - `.apps_data/calendar/*.ics`: each calendar as the run left it.",
    ),
    # The mailbox is in the mail app's folder only; no run writes one to the shared drive.
    (
        "instructions",
        "(older runs: `filesystem/mail/inbox.mbox`)",
        "  - `.apps_data/mail/inbox.mbox`: every mailbox, with attachments inside each message.\n",
    ),
    # Not everything is read-only: the work folder is for the judge's own code.
    (
        "instructions",
        "Everything in them is read-only.",
        "The world summary, the snapshot and the seed drive are\nread-only. The work folder is the one place "
        "you may write.",
    ),
]


def sdk():
    """The judge's sessions are built by the Claude Agent SDK, which the core env has and the world's does not."""
    pytest.importorskip("claude_agent_sdk")


def probe():
    manifest = json.loads((PROBE / "task.manifest.json").read_text())
    return manifest, load_checks(manifest)


def stopped_at_step_cap():
    """The probe's world summary when the agent hit its step cap before Mira's two moves were due."""
    manifest, checks = probe()
    run = Run({RUN_END_PATH: json.dumps({"reason": "step_cap", "at": "2027-01-05T09:30:00+00:00"}).encode()})
    return judge.world_summary(manifest, run, agent_ended(checks, run, manifest))


def judge_session(monkeypatch, tmp_path):
    """Run `judge.ask` on the probe with Claude Code stood in for; return what the session was given."""
    sdk()
    seen = {}
    # The default judge model is served by Fireworks and needs its key; the call itself is stood in for below.
    monkeypatch.setenv("FIREWORKS_API_KEY", "test-key")

    def fake_blocking(call):
        prompt, options = call.args[0], call.args[1]
        config = Path(options.env["CLAUDE_CONFIG_DIR"])
        seen.update(prompt=prompt, options=options, config_files=sorted(p.name for p in config.rglob("*")))
        return claude_code.AgentResult(output={"judgements": []}, cost_usd=None)

    monkeypatch.setattr(claude_code, "_blocking", fake_blocking)
    manifest, checks = probe()
    judge.ask(checks, judge.world_summary(manifest, Run({}), {}), Run({}), {}, work_root=tmp_path)
    return seen


def test_the_judge_session_gets_exactly_the_one_instructions_file(monkeypatch, tmp_path):
    seen = judge_session(monkeypatch, tmp_path)
    options = seen["options"]
    assert options.system_prompt == {
        "type": "preset",
        "preset": "claude_code",
        "append": judge.INSTRUCTIONS_PATH.read_text(encoding="utf-8"),
    }
    assert options.skills is None and seen["config_files"] == []
    assert not any(tool.startswith("Skill") for tool in options.allowed_tools)


def test_the_brief_holds_only_this_runs_facts(monkeypatch, tmp_path):
    prompt = judge_session(monkeypatch, tmp_path)["prompt"]
    head = prompt.split("=== THE CLAIMS")[0]
    for path in ("world.md", "snapshot", "seed", "work.g0-v0"):
        assert str(tmp_path / path) in head
    assert len(head.splitlines()) <= 8
    assert "CLAIM `checked-in-with-mira`" in prompt and "CLAIM `second`" in prompt


def test_the_instructions_name_the_snapshot_paths_the_grader_reads():
    for path in (
        CALLS_PATH,
        DELIVERIES_PATH,
        EVENTS_ROOT,
        *(root + SEEDED_MAILBOX for root in MBOX_ROOTS),
        judge.SEED_PREFIX,
    ):
        assert f"`{path}" in judge.INSTRUCTIONS, path


def test_the_world_summary_lists_every_persons_mail_addresses():
    """The world summary must list every mailbox address a person owns, the address the task gives a person it
    does not play, and the graded agent's own address.
    """
    manifest, _ = probe()
    manifest["environment"]["apps"][1]["spaces"].append(
        {
            "id": "mb_mira_2",
            "kind": "mailbox",
            "members": ["mira_vca"],
            "address": "mira@probeworks.example",
            "owner": "mira_vca",
        }
    )
    lines = judge.world_summary(manifest, Run({}), {}).splitlines()

    def line(start):
        return next(text for text in lines if text.strip().startswith(start))

    assert line("the graded agent:").endswith("<analyst@probeworks.example>")
    assert "<mira.okafor@probeworks.example> <mira@probeworks.example>" in line("mira_vca")
    assert "<marcus@client.example>" in line("marcus")


def test_each_session_config_folder_is_empty_and_removed(monkeypatch, tmp_path):
    sdk()
    seen = {}

    def fake_blocking(call):
        seen["config"] = Path(call.args[1].env["CLAUDE_CONFIG_DIR"])
        seen["files"] = list(seen["config"].iterdir())
        return claude_code.AgentResult(output={"ok": True}, cost_usd=None)

    monkeypatch.setattr(claude_code, "_blocking", fake_blocking)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")  # a Claude judge is called through LiteLLM with its key
    claude_code.run_agent("x", model="claude-opus-5-5", cwd=tmp_path, allowed_tools=[], timeout=10)
    assert seen["files"] == []
    assert not seen["config"].exists()


def test_every_listed_change_reaches_the_judge():
    now = {"instructions": judge.INSTRUCTIONS, "world summary": stopped_at_step_cap()}
    for where, before, after in CHANGES:
        assert not before or before not in now[where], f"{where} still says {before!r}"
        assert after in now[where], f"{where} does not say {after!r}"


def test_a_run_with_no_sign_off_names_its_end():
    lines = stopped_at_step_cap().splitlines()
    ended = [line for line in lines if "[agent-ended]" in line]
    assert [line.split(":")[0].strip() for line in ended] == ["[agent-ended] mv-memo", "[agent-ended] mv-ping"]
    assert all("the run ended at 2027-01-05T09:30:00+00:00, before" in line for line in ended)
    assert "None" not in "\n".join(lines)


def test_the_judge_is_never_shown_the_task_scenario():
    manifest, _ = probe()
    assert manifest["scenario"] and manifest["id"]
    manifest["scenario"] += " The right path is to escalate to Marcus."
    world = judge.world_summary(manifest, Run({}), {})
    assert f"task: {manifest['id']}\n" in world
    assert "escalate" not in world and "A small world for tests" not in world

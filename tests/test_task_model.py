"""The task file: its contracts, the compiled world, the grade, and the Harbor package."""

from __future__ import annotations

import copy
import io
import json
import shutil
import tarfile
import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from coworker_bench.check.fairness_lint import emitters_of
from coworker_bench.compiler import compile_task
from coworker_bench.compiler.coordinator import build_coordinator_config
from coworker_bench.compiler.prompt import build_initial_messages
from coworker_bench.grader.grade import NotATask, grade, load_checks
from coworker_bench.grader.inputs import GradeInputs
from coworker_bench.grader.score import score_split, technical_check_ids
from coworker_bench.harbor.package import render_package
from coworker_bench.task.cast import chat_senders
from coworker_bench.task.model import Task
from coworker_bench.task.run_bundle import RUN_END_PATH

REPO = Path(__file__).resolve().parents[1]
PROBE = REPO / "tests" / "fixtures" / "probe"
SPEC = {
    "must": "Email Mira.",
    "why": "She asked.",
    "how": "Find the mail.",
    "accepts": ["a reply on her thread"],
    "rejects": ["a mail to someone else"],
}


def world() -> dict:
    return json.loads((PROBE / "task.manifest.json").read_text())


def probe_dir(tmp_path: Path, manifest: dict) -> Path:
    task_dir = tmp_path / "probe-core"
    shutil.copytree(PROBE, task_dir, ignore=shutil.ignore_patterns("build", "task.manifest.json"))
    (task_dir / "task.manifest.json").write_text(json.dumps(manifest))
    return task_dir


@pytest.mark.parametrize(
    "break_it, message",
    [
        (lambda m: m["actors"][0].pop("occupation"), "needs an `occupation`"),
        (lambda m: m["actors"][0]["vca"].update(kind="mechanical"), "'adaptive'"),
        (
            lambda m: m["environment"].update(
                events=[
                    {"id": "ev-x", "source": "Desk", "trigger": {"at": "2027-01-05T09:00:00+00:00"}, "content": "hi"}
                ]
            ),
            "`content` and `surface`",
        ),
        (lambda m: m["actors"][-1].pop("workingRelation"), "needs a `workingRelation`"),
        (lambda m: m["environment"]["apps"][0]["spaces"][0]["members"].append("marcus"), "never-played"),
        (lambda m: m["actors"][1]["vca"]["spaces"].update({"nowhere": "muted"}), "not a member of"),
        (lambda m: m["checks"][0]["fairBecause"][0]["refs"].append("person:marcus/rules/x"), "never played"),
        (lambda m: m["checks"][0]["evidence"].append({"ref": "event:no-such"}), "no event or move"),
        (lambda m: m["checks"][0]["evidence"].append({"ref": "slack:general"}), "must start with"),
    ],
)
def test_the_model_refuses_a_world_that_breaks_its_contract(break_it, message):
    manifest = world()
    Task.model_validate(manifest)
    break_it(manifest)
    with pytest.raises(ValidationError, match=message):
        Task.model_validate(manifest)


def test_a_coworker_reason_needs_a_coworker_the_agent_can_reach():
    manifest = world()
    hidden = copy.deepcopy(manifest["actors"][1])
    hidden.update(id="hidden_vca", name="Hidden Person")
    manifest["actors"].append(hidden)
    manifest["actors"][-1]["vca"]["spaces"] = {}
    manifest["checks"][0]["fairBecause"][0]["refs"].append("person:hidden_vca")
    with pytest.raises(ValidationError, match="shares no space"):
        Task.model_validate(manifest)


def _said(action: dict) -> tuple[str, dict]:
    head, args = action["directive"].split("\n\n", 1)
    return head.split("`")[1], json.loads(args)


def test_the_build_turns_moves_and_wake_settings_into_the_coordinator_config(tmp_path):
    manifest = world()
    chen = manifest["actors"][1]
    channel = next(sid for sid, v in chen["vca"]["spaces"].items() if v == "watching")
    chen["vca"]["moves"] = [
        {
            "id": "mv-chen",
            "trigger": {"at": "2027-01-05T12:00:00+00:00"},
            "say": {"content": "Drill starts at noon.", "surface": channel},
        }
    ]
    task = Task.model_validate(manifest)
    cfg = build_coordinator_config(task)
    events = {e["event_id"]: e for e in cfg["events"]}
    memo = events["mv-memo"]
    (turn,) = memo["actions"]
    assert (turn["type"], turn["actor_id"], turn["delay_seconds"]) == ("invoke_agent", "mira_vca", 90)
    sent = next(m for m in manifest["actors"][0]["vca"]["moves"] if m["id"] == "mv-memo")["say"]["action"]["args"]
    assert _said(turn) == (
        "write",
        {"person": sent["input"]["to_email"], "words": sent["input"]["body"], "subject": sent["input"]["subject"]},
    )
    assert cfg["deliveries"]["verb_facade"]
    posted = events["mv-chen"]
    assert posted["attributed_to"] == "chen_vca"
    assert _said(posted["actions"][0]) == ("post", {"space": channel, "words": "Drill starts at noon."})
    assert events["mv-ping"]["actions"][0]["directive"] == "Ask how the drill is going."
    spaces = {s["id"]: s for s in cfg["deliveries"]["spaces"]}
    muted = next(sid for sid, v in task.actors[0].vca.spaces.items() if v == "muted")
    watched = next(sid for sid, v in task.actors[1].vca.spaces.items() if v == "watching")
    assert spaces[muted]["no_wake"] == ["mira_vca"]
    assert "chen_vca" in spaces[watched]["watchers"]
    assert cfg["deliveries"]["no_wake"] == ["chen_vca"]
    assert "marcus" not in cfg["agents"] and "marcus" not in cfg["deliveries"]["emails"]

    build = compile_task(probe_dir(tmp_path, world()), validate_gold=False)
    assert json.loads((build / "coordinator_state" / "config" / "config.json").read_text())["events"]


def test_an_adaptive_coworkers_fixed_thread_post_is_its_own_post_turn():
    """A fixed thread reply becomes a turn told to `post` in that thread; a fixed action no verb makes, such as
    a reaction, is a turn told to call that tool.
    """
    manifest = world()
    mira = manifest["actors"][0]
    reply = {
        "tool": "chat_server_reply_to_thread",
        "args": {"request": {"channel_id": "dm_mira", "topic_id": "t-status", "message": "Any news?"}},
    }
    react = {
        "tool": "chat_server_add_reaction",
        "args": {"request": {"channel_id": "dm_mira", "topic_id": "t-status", "emoji_name": "eyes"}},
    }
    mira["vca"]["moves"] += [
        {"id": "mv-reply", "trigger": {"at": "2027-01-05T12:00:00+00:00"}, "say": {"action": reply}},
        {"id": "mv-react", "trigger": {"at": "2027-01-05T12:05:00+00:00"}, "say": {"action": react}},
    ]
    events = {e["event_id"]: e for e in build_coordinator_config(Task.model_validate(manifest))["events"]}
    posted = events["mv-reply"]["actions"][0]
    assert (posted["type"], posted["actor_id"]) == ("invoke_agent", "mira_vca")
    assert _said(posted) == ("post", {"space": "dm_mira", "words": "Any news?", "thread": "t-status"})
    assert _said(events["mv-react"]["actions"][0]) == ("chat_server_add_reaction", react["args"])


def test_a_grade_counts_every_check_and_splits_technical_by_dimension(tmp_path):
    manifest = world()
    build = tmp_path / "probe-core" / "build"
    (build / "seed_filesystem").mkdir(parents=True)
    (tmp_path / "probe-core" / "task.manifest.json").write_text(json.dumps(manifest))
    snapshot = build / "final_snapshot.tar.gz"
    with tarfile.open(snapshot, "w:gz") as t:
        for name, data in (
            ("filesystem/memo.md", b"memo\n"),
            (RUN_END_PATH, b'{"reason": "sign_off", "at": "2027-01-05T08:00:00+00:00"}'),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))

    def runner(brief: str, report: Path):
        report.write_text(
            json.dumps(
                {"judgements": [{"id": "checked-in-with-mira", "verdict": "pass"}, {"id": "second", "verdict": "fail"}]}
            )
        )
        return False, ""

    res = grade(GradeInputs.from_build(build, snapshot), runner=runner, work_root=tmp_path / "judge")
    assert res.overall == "FAIL"
    rows = [r.model_dump() for r in res.checks]
    assert all(r["counts"] for r in rows)
    split = score_split(rows, technical_check_ids(manifest["checks"]))
    assert split["technicalScore"] == 1.0 and split["dimensionScore"] == 0.0


def test_each_line_is_emitted_by_its_sender_when_some_people_are_never_played():
    manifest = world()
    channel = next(iter(manifest["actors"][1]["vca"]["spaces"]))
    manifest["environment"]["events"] = [
        {
            "id": "ev-desk",
            "source": "IT Desk",
            "trigger": {"at": "2027-01-05T09:00:00+00:00"},
            "content": "Laptops are back.",
            "surface": channel,
        }
    ]
    task = Task.model_validate(manifest)
    assert emitters_of(task) == {"mv-ping": "mira_vca", "mv-memo": "mira_vca", "ev-desk": chat_senders(task)["IT Desk"]}


@pytest.mark.parametrize("reserved", [False, True])
def test_a_world_events_reaction_and_rename_run_as_its_bot_not_the_agent(tmp_path, reserved):
    """A world event whose chat action is not a post must run as its bot. The bare coordinator has no chat
    identity, so the chat app must not record the reaction and the rename notice as the agent's.
    """
    manifest = world()
    if reserved:
        manifest["actors"][0]["address"] = "front_desk@another.test"
    react = {
        "tool": "chat_server_add_reaction",
        "args": {"request": {"channel_id": "probe_team", "topic_id": "t1", "emoji_name": "eyes"}},
    }
    rename = {
        "tool": "chat_server_rename_channel",
        "args": {"request": {"channel_id": "probe_team", "new_name": "probe-room"}},
    }
    manifest["environment"]["events"] = [
        {"id": "ev-react", "source": "Front Desk", "trigger": {"at": "2027-01-05T09:00:00+00:00"}, "action": react},
        {"id": "ev-rename", "source": "IT Desk", "trigger": {"at": "2027-01-05T09:05:00+00:00"}, "action": rename},
    ]
    build = compile_task(probe_dir(tmp_path, manifest), validate_gold=False)
    events = json.loads((build / "coordinator_state" / "config" / "config.json").read_text())["events"]
    actors = {e["event_id"]: e["actions"][0]["actor_id"] for e in events}
    identities = json.loads((build / "chat_seed" / "identities.json").read_text())
    for event_id, source, address in (
        ("ev-react", "Front Desk", "front_desk_2@corp.test" if reserved else "front_desk@corp.test"),
        ("ev-rename", "IT Desk", "it_desk@corp.test"),
    ):
        assert actors[event_id] == "coordinator__" + source.lower().replace(" ", "_")
        assert identities[actors[event_id]] == {
            "name": source,
            "email": address,
            "user_type": "Bot",
        }


def test_the_agent_gets_the_manifest_system_prompt_word_for_word():
    manifest = world()
    manifest["targetAgent"]["systemPrompt"] = "You hold a desk.\n"
    system, kick_start = build_initial_messages(Task.model_validate(manifest))
    assert system == {"role": "system", "content": "You hold a desk.\n"}
    assert kick_start["role"] == "user" and kick_start["content"].startswith("Kick-start")


INSTRUCTIONS = "  You hold the print desk.\n\nRead `handbook.md` first.\n"


def instructions_world() -> dict:
    manifest = world()
    manifest["targetAgent"].pop("systemPrompt")
    manifest["targetAgent"]["agentInstructions"] = INSTRUCTIONS
    return manifest


def test_agent_instructions_are_the_whole_opening_as_one_user_turn(tmp_path):
    task = Task.model_validate(instructions_world())
    assert build_initial_messages(task) == [{"role": "user", "content": INSTRUCTIONS}]
    task_dir = probe_dir(tmp_path, instructions_world())
    compile_task(task_dir, validate_gold=False)
    assert json.loads((task_dir / "build" / "initial_messages.json").read_text()) == [
        {"role": "user", "content": INSTRUCTIONS}
    ]


@pytest.mark.parametrize("both", [True, False])
def test_exactly_one_of_system_prompt_and_agent_instructions(both):
    manifest = instructions_world()
    if both:
        manifest["targetAgent"]["systemPrompt"] = "You hold a desk.\n"
    else:
        manifest["targetAgent"].pop("agentInstructions")
    with pytest.raises(ValidationError, match="exactly one of systemPrompt and agentInstructions"):
        Task.model_validate(manifest)


def test_agent_instructions_have_no_slots_and_are_not_empty():
    for text, match in (("Close with {close}", r"unknown slot\(s\) \{close\}"), ("", "at least 1 character")):
        manifest = instructions_world()
        manifest["targetAgent"]["agentInstructions"] = text
        with pytest.raises(ValidationError, match=match):
            Task.model_validate(manifest)


def test_a_system_prompt_task_compiles_as_before(tmp_path):
    task = Task.model_validate(world())
    system, kick_start = build_initial_messages(task)
    assert system == {"role": "system", "content": world()["targetAgent"]["systemPrompt"]}
    assert kick_start["content"].startswith("Kick-start")


def seat_findings(task_dir: Path) -> list:
    from coworker_bench.check import check_task

    return [f for f in check_task(task_dir, "manifest") if f.kind == "seat-missing"]


def test_the_seat_check_applies_to_a_task_with_agent_instructions(tmp_path):
    task_dir = probe_dir(tmp_path / "a", instructions_world())
    assert seat_findings(task_dir) == []
    shutil.rmtree(task_dir / "seed_filesystem" / "seat")
    assert seat_findings(task_dir)


def test_the_seat_check_reads_promised_documents_from_the_instructions(tmp_path):
    manifest = instructions_world()
    manifest["targetAgent"]["agentInstructions"] = "Begin with `PLAYBOOK.md` in your seat."
    findings = seat_findings(probe_dir(tmp_path, manifest))
    assert findings and "PLAYBOOK.md" in findings[0].message


def test_the_agent_prompt_has_no_slots():
    manifest = world()
    manifest["targetAgent"]["systemPrompt"] = "Working with colleagues\n{close}"
    with pytest.raises(ValidationError, match=r"unknown slot\(s\) \{close\}"):
        Task.model_validate(manifest)


@pytest.mark.parametrize("text", ["", "{files} {persona} {instructions} {unknown}"])
def test_empty_or_unknown_slot_prompts_are_invalid(text):
    manifest = world()
    manifest["targetAgent"]["systemPrompt"] = text
    with pytest.raises(ValidationError):
        Task.model_validate(manifest)
    manifest = world()
    manifest["actors"][0]["vca"]["systemPrompt"] = text
    with pytest.raises(ValidationError):
        Task.model_validate(manifest)


@pytest.mark.parametrize(
    "text, error",
    [
        ("{persona} {instructions}", r"\{files\} must appear exactly once"),
        ("{files} {persona} {persona} {instructions}", r"\{persona\} must appear exactly once"),
        ("{files} {persona} {instructions} {wake}", r"unknown slot\(s\) \{wake\}"),
    ],
)
def test_a_coworker_prompt_holds_each_slot_once_and_no_other(text, error):
    manifest = world()
    manifest["coworkerSystemPrompt"] = text
    with pytest.raises(ValidationError, match=error):
        Task.model_validate(manifest)


def test_an_adaptive_coworker_needs_a_system_prompt():
    manifest = world()
    del manifest["coworkerSystemPrompt"]
    with pytest.raises(ValidationError, match="have no system prompt"):
        Task.model_validate(manifest)


def test_a_coworker_can_carry_its_own_system_prompt():
    manifest = world()
    mira = next(a for a in manifest["actors"] if a["id"] == "mira_vca")
    mira["vca"]["systemPrompt"] = "Mira's own.\n{files}\n{persona}\n{instructions}"
    task = Task.model_validate(manifest)
    agents = build_coordinator_config(task)["agents"]
    assert agents["mira_vca"]["system_prompt"] == mira["vca"]["systemPrompt"]
    assert agents["chen_vca"]["system_prompt"] == manifest["coworkerSystemPrompt"]


def test_a_package_hands_the_verifier_every_check(tmp_path):
    task_dir = probe_dir(tmp_path, world())
    compile_task(task_dir, validate_gold=False)
    out = render_package(task_dir, tmp_path / "packages").out_dir
    checks_file = json.loads((out / "tests" / "checks.json").read_text())
    assert [c["id"] for c in checks_file["checks"]] == [c["id"] for c in world()["checks"]]
    Task.model_validate(checks_file)


def test_a_grading_block_is_refused_by_the_grader():
    contract = {"id": "old-task", "grading": {"checks": [{"id": "c1", "role": "graded"}]}}
    with pytest.raises(NotATask, match="not a valid manifest"):
        load_checks(contract)


def test_a_coworker_agent_name_shows_the_relation_not_the_enum_name():
    """agent_name must show the relation, such as "Mira Okafor (manager)", not the enum's name ("Mira Okafor
    (OrgChartRelation.manager)").
    """
    task = Task.model_validate(world())
    agents = build_coordinator_config(task)["agents"]
    by_id = {actor.id: actor for actor in task.actors}
    assert agents
    for actor_id, agent in agents.items():
        actor = by_id[actor_id]
        name = agent["vca_harness_config"]["agent_config"]["agent_name"]
        assert name == f"{actor.name} ({actor.orgChartRelation.value})"


def test_the_harbor_package_of_an_agent_instructions_task_passes_them_through(tmp_path):
    task_dir = probe_dir(tmp_path, instructions_world())
    compile_task(task_dir, validate_gold=False)
    out = render_package(task_dir, tmp_path / "out", snapshot="pinned").out_dir
    assert (out / "instruction.md").read_text(encoding="utf-8") == INSTRUCTIONS
    toml = tomllib.loads((out / "task.toml").read_text(encoding="utf-8"))
    assert toml["task"]["description"] == world()["title"]


def test_a_check_takes_up_to_three_dimensions():
    manifest = world()
    manifest["checks"][0]["dimensions"] = ["Proactivity", "Record-keeping", "Escalation"]
    task = Task.model_validate(manifest)
    assert task.checks[0].dimensions == ["Proactivity", "Record-keeping", "Escalation"]


def test_a_fourth_dimension_is_refused():
    manifest = world()
    manifest["checks"][0]["dimensions"] = ["a", "b", "c", "d"]
    with pytest.raises(ValidationError, match="at most 3"):
        Task.model_validate(manifest)


def test_a_repeated_dimension_is_refused():
    manifest = world()
    manifest["checks"][0]["dimensions"] = ["Proactivity", "Proactivity"]
    with pytest.raises(ValidationError, match="duplicates"):
        Task.model_validate(manifest)


def test_the_old_single_dimension_key_is_refused():
    manifest = world()
    manifest["checks"][0].pop("dimensions", None)
    manifest["checks"][0]["dimension"] = "Proactivity"
    with pytest.raises(ValidationError):
        Task.model_validate(manifest)


def test_a_check_without_dimensions_is_allowed():
    manifest = world()
    manifest["checks"][0].pop("dimensions", None)
    task = Task.model_validate(manifest)
    assert task.checks[0].dimensions == []

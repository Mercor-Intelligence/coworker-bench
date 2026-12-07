"""Gold leaves: the whole cast scripted so every check should PASS, and fork leaves that flip one decision so
exactly the check it governs should FAIL.

A leaf is a compiled world with config edits: the target agent and each puppeteered coworker become
`scripted_agent`s, and unauthored reactive delays are shortened so a scripted coworker answers before the
scripted target finishes. Leaves come from the manifest's goldExecution (gold_execution.lower_gold_execution).
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from coworker_bench.compiler.assets import symlink_error, symlinks_in

# A scripted turn is one tool-call dict `{"tool": ..., "args": {...}}` or a list of them (parallel calls); a
# script is a list of turns. See src/coworker_bench/agent/scripted_agent/main.py.
Turn = "dict | list[dict]"
Script = "list"

_COPY_IGNORE = shutil.ignore_patterns("final_snapshot.tar.gz", "grade.*.json", "trajectory.*.json", "__pycache__")


@dataclass
class Leaf:
    """One gold run: the whole cast's scripts + the verdict it should produce."""

    name: str
    target: list  # the target agent's scripted turns
    coworkers: dict[str, list] = field(default_factory=dict)  # vca_id -> scripted turns
    live_coworkers: set = field(default_factory=set)  # vca_ids left LIVE (reactive loop_agent)
    expected_overall: str = "PASS"  # PASS | FAIL | VOID
    expected_fail: set = field(default_factory=set)  # demand-check ids that should be ok=False
    note: str = ""  # human-readable: what this leaf demonstrates


# One name for the scripted seat: the target's agent_config, each puppeteered coworker's harness and the
# coordinator config must agree.
SCRIPTED_HARNESS = "scripted_agent"
LEAF_TIME_MODEL = {
    "reasoning": {
        "mode": "fixed",
        "seconds": 0.0,
        "tokens_per_second": 30.0,
        "max_seconds": None,
    },
    "tools": {
        "mode": "fixed",
        "seconds": 0.0,
    },
    "allow_await_next": True,
}


def _patch_agent_config(build: Path, script: list) -> None:
    """Target agent → scripted_agent playing `script` (keeps the existing timeout/max_steps knobs)."""
    p = build / "agent_config.json"
    cfg = json.loads(p.read_text())
    cfg["agent_config_id"] = SCRIPTED_HARNESS
    cfg.setdefault("agent_config_values", {})["script"] = script
    p.write_text(json.dumps(cfg, indent=2))


def _patch_coordinator_config(build: Path, coworkers: dict[str, list], live_coworkers: set, invoke_delay: int) -> None:
    """Puppeteer the named coworkers as scripted_agents and de-race the reactive invokes.

    `live_coworkers` must exist in the config but stay unpatched: they keep their `loop_agent` LLM harness (needs
    an LLM key). Unauthored delays become `invoke_delay` so a scripted coworker replies before the scripted target
    finishes; a delay the author wrote survives. Authorship shows as an entry in the sparse `wake_delays` map
    (`vca.notice_delay_seconds`) or a non-zero `invoke_agent` `delay_seconds` (`CoworkerMove.delay_seconds`)."""
    p = build / "coordinator_state" / "config" / "config.json"
    cfg = json.loads(p.read_text())

    # The target seat is a puppet here: compile stamped `loop_agent`, and the coordinator would refuse the scripted
    # driver the clock verbs (`wait`, `await_next`). See src/coworker_bench/environment/coordinator/tool_audience.py.
    cfg["target_harness"] = SCRIPTED_HARNESS

    agents = cfg.get("agents", {})
    overlap = set(coworkers) & set(live_coworkers)
    if overlap:
        raise SystemExit(
            f"gold: coworker(s) {sorted(overlap)} are both scripted and live — each coworker must be one or the other."
        )
    for vca_id in live_coworkers:
        if vca_id not in agents:
            raise SystemExit(f"gold: live coworker {vca_id!r} not in coordinator config agents ({sorted(agents)})")
    for vca_id, script in coworkers.items():
        if vca_id not in agents:
            raise SystemExit(f"gold: coworker {vca_id!r} not in coordinator config agents ({sorted(agents)})")
        harness = agents[vca_id]["vca_harness_config"]
        ac = harness.setdefault("agent_config", {})
        ac["agent_config_id"] = SCRIPTED_HARNESS
        values = ac.setdefault("agent_config_values", {})
        if isinstance(script, dict) and "slices" in script:
            # Per-wake slices: invocation N plays slices[N] only.
            values["slices"] = script["slices"]
        else:
            values["script"] = script

    # Only a live coworker takes a model turn; a scripted coworker's fixed lines play as direct calls.
    for event in cfg.get("events", []):
        if event.get("attributed_to") not in live_coworkers:
            event["actions"] = [action.get("say_call") or action for action in event.get("actions", [])]

    # A non-zero delay_seconds was authored; 0 is compile's default for no delay.
    for event in cfg.get("events", []):
        for action in event.get("actions", []):
            if action.get("type") == "invoke_agent" and action.get("delay_seconds") == 0:
                action["delay_seconds"] = invoke_delay

    # `wake_delays` holds authored delays and is left alone.
    if isinstance(cfg.get("deliveries"), dict):
        cfg["deliveries"]["wake_delay_seconds"] = invoke_delay

    cfg["time_model"] = LEAF_TIME_MODEL
    p.write_text(json.dumps(cfg, indent=2))


def _patch_provenance_stamp(build: Path) -> None:
    p = build / "orchestrator_config.json"
    if not p.exists():
        return
    cfg = json.loads(p.read_text())
    cfg["timeModel"] = LEAF_TIME_MODEL
    p.write_text(json.dumps(cfg, indent=2))


def prepare_leaf(src_build: Path, leaf_dir: Path, leaf: Leaf, invoke_delay: int) -> Path:
    """Materialize an isolated, puppeteered build for `leaf` under `leaf_dir/build`; return it."""
    dst = leaf_dir / "build"
    # Check the whole build: the patches below write into it, and a link would carry the write out of the leaf.
    if links := symlinks_in(src_build, tuple(sorted(p.name for p in Path(src_build).iterdir()))):
        raise ValueError(symlink_error(src_build, links))
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src_build, dst, ignore=_COPY_IGNORE, symlinks=True)
    _patch_agent_config(dst, leaf.target)
    _patch_coordinator_config(dst, leaf.coworkers, leaf.live_coworkers, invoke_delay)
    _patch_provenance_stamp(dst)
    (leaf_dir / "scripts.json").write_text(
        json.dumps(
            {"target": leaf.target, "coworkers": leaf.coworkers, "live_coworkers": sorted(leaf.live_coworkers)},
            indent=2,
        )
    )
    return dst

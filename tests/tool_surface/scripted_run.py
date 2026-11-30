"""Freeze what a run looks like end to end, without a model."""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import gateway_freeze as gf
import httpx

GOLDEN = gf.HERE / "golden" / "scripted_run.json"
AGENTS_DIR = "/app/runtimes/agent"
SCRIPT = [
    {"tool": "filesystem_server_list_files", "args": {"path": "/"}},
    [
        {"tool": "mail_server_list_mails", "args": {"request": {"limit": 5}}},
        {"tool": "chat_server_list_channels", "args": {"request": {}}},
    ],
    {"tool": "calendar_server_calendar", "args": {"request": {"action": "list"}}},
    {"tool": "filesystem_server_read_text_file", "args": {"file_path": "/does/not/exist.txt"}},
    {"tool": "no_such_tool", "args": {}},
    {"tool": "code_execution_server_code_exec", "args": {"request": {"code": "echo hi; ls /app 2>&1 | head -2"}}},
]
AGENT_ADDRESS = "robin.ashby@larkspur.example"
COWORKER = "dana_vca"
COWORKER_SCRIPT = [
    {
        "tool": "mail_server_send_mail",
        "args": {
            "input": {
                "from_email": AGENT_ADDRESS,
                "to_email": "dana.whitlow@copperleaf.example",
                "subject": "Proof approval",
                "body": "Can you confirm the proof by 3pm Wednesday?",
            }
        },
    },
    {"tool": "await_next", "args": {}},
    {"tool": "sign_off", "args": {}},
]
COWORKER_REPLY = [
    {"tool": "write", "args": {"person": AGENT_ADDRESS, "words": "Got it, you will have it by 3pm Wednesday."}}
]
# Minted per run: mail Message-IDs, coworker run ids, and the mbox "From " separator's wall clock.
MASKS = (
    (re.compile(r"\d{9,}\.\d+\.\d+@"), "<id>@"),
    (re.compile(r"run_[0-9a-f]{32}"), "run_<id>"),
    (re.compile(r"(?m)^From MAILER-DAEMON .*$"), "From MAILER-DAEMON <date>"),
    # Fields the coordinator stamps with the real clock. Simulated times (the clock, event times)
    # live under other keys and stay compared.
    (
        re.compile(r'(\\?)"(timestamp|wall_time|started_at|completed_at|occurred_at|observed_at)\1": ?\1"[^"\\]*\1"'),
        r'\1"\2\1": \1"<wall clock>\1"',
    ),
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "<uuid>"),
    (re.compile(r'"(time_elapsed|elapsed_seconds|duration_ms|duration_seconds|pid)": ?[0-9.e+-]+'), r'"\1": 0'),
    (re.compile(r"created=\d+"), "created=0"),
)


def agent_config(script: list) -> dict:
    return {
        "agent_config_id": "scripted_agent",
        "agent_name": "Target Agent",
        "agent_config_values": {
            "timeout": 600,
            "max_steps": 20,
            "tool_call_timeout": 600,
            "llm_response_timeout": 300,
            "max_text_only_turns": 3,
            "script": script,
            # this script provokes the error paths on purpose; a gold run stops there
            "stop_on_failed_call": False,
        },
    }


def mask(text: str) -> str:
    for pattern, replacement in MASKS:
        text = pattern.sub(replacement, text)
    return text


def world_with_scripted_coworker() -> Path:
    """A copy of the fixture where the coworker plays COWORKER_REPLY instead of calling a model."""
    world = Path(tempfile.mkdtemp()) / "world"
    shutil.copytree(gf.FIXTURE, world)
    config_path = world / "coordinator_state" / "config" / "config.json"
    config = json.loads(config_path.read_text())
    harness = config["agents"][COWORKER]["vca_harness_config"]["agent_config"]
    harness["agent_config_id"] = "scripted_agent"
    harness["agent_config_values"]["script"] = COWORKER_REPLY
    config_path.write_text(json.dumps(config, indent=2))
    return world


VOLATILE = ("time_elapsed", "usage")


def snapshot_digest(path: Path) -> dict[str, str]:
    """Every member of the final snapshot and the sha256 of its masked content."""
    out = {}
    with tarfile.open(path) as tar:
        for member in tar.getmembers():
            name = mask(member.name)
            if not member.isfile():
                out[name] = "dir"
            else:
                data = mask(tar.extractfile(member).read().decode("utf-8", "surrogateescape"))
                out[name] = hashlib.sha256(data.encode("utf-8", "surrogateescape")).hexdigest()
    return dict(sorted(out.items()))


def run_once(script: list, world: Path) -> dict:
    logs = Path(tempfile.mkdtemp())  # where /data/finalize writes the snapshot
    gf.FIXTURE, fixture = world, gf.FIXTURE
    try:
        gateway = gf.start_gateway(world_logs=str(logs))
    finally:
        gf.FIXTURE = fixture
    try:
        tmp = Path(tempfile.mkdtemp())
        (tmp / "messages.json").write_text(
            json.dumps([{"role": "system", "content": "system"}, {"role": "user", "content": "brief"}])
        )
        (tmp / "agent_config.json").write_text(json.dumps(agent_config(script)))
        subprocess.run(
            [
                "uv",
                "run",
                "-q",
                "--frozen",
                "python",
                "-m",
                "coworker_bench.agent.main",
                "--trajectory-id",
                "scripted",
                "--mcp-gateway-url",
                f"{gf.GATEWAY}/mcp/",
                "--orchestrator-model",
                "anthropic/claude-opus-5-5",
                "--initial-messages",
                str(tmp / "messages.json"),
                "--agent-config",
                str(tmp / "agent_config.json"),
                "--output",
                str(tmp / "trajectory.json"),
            ],
            cwd=AGENTS_DIR,
            env={**os.environ, "PYTHONPATH": "/app/src"},
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        httpx.post(f"{gf.GATEWAY}/data/finalize", timeout=600).raise_for_status()
    finally:
        gf.stop(gateway)
    trajectory = json.loads(mask((tmp / "trajectory.json").read_text()))
    return {
        "trajectory": {k: v for k, v in trajectory.items() if k not in VOLATILE},
        "final_snapshot": snapshot_digest(logs / "final_snapshot.tar.gz"),
    }


def surface() -> dict:
    return {
        "agent": run_once(SCRIPT, gf.FIXTURE),
        "coworker": run_once(COWORKER_SCRIPT, world_with_scripted_coworker()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help="regenerate golden/scripted_run.json")
    args = parser.parse_args()
    gf.isolate()
    if gf._listening():
        raise SystemExit(f"a gateway is already running at {gf.GATEWAY}; stop it first")
    current = gf.render(surface())
    if args.write:
        GOLDEN.write_text(current, encoding="utf-8")
        print(f"wrote {GOLDEN.relative_to(gf.REPO)}")
        return 0
    expected = GOLDEN.read_text(encoding="utf-8") if GOLDEN.exists() else ""
    if current == expected:
        print("scripted run: unchanged")
        return 0
    sys.stdout.writelines(
        difflib.unified_diff(
            expected.splitlines(keepends=True),
            current.splitlines(keepends=True),
            "golden/scripted_run.json",
            "current/scripted_run.json",
        )
    )
    print("\nSCRIPTED RUN CHANGED", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

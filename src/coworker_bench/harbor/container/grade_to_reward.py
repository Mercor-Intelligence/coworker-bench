"""Grade a world snapshot with Coworker Bench's grader and write Harbor's reward.json.

    /app/.venv/bin/python /opt/coworker-bench/grade_to_reward.py \
        --contract /tests/checks.json --seed-filesystem /tests/seed/files \
        --snapshot /logs/world/final_snapshot.tar.gz

The reward itself comes from `coworker_bench.grader.score.reward_json`. A grade that leaves no
reward (INCOMPLETE) exits 4, and test.sh records a grading error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from coworker_bench.grader.claude_code import judge_call_args
from coworker_bench.grader.grade import grade, print_result
from coworker_bench.grader.inputs import GradeInputs
from coworker_bench.grader.score import grade_details, reward_details, reward_json

OUT = Path("/logs/verifier")
EXIT_NO_REWARD = 4


def load_inputs(contract: Path, seed_filesystem: Path, snapshot: Path) -> GradeInputs:
    try:
        return GradeInputs.from_paths(contract, seed_filesystem, snapshot)
    except ValueError as e:
        raise SystemExit(str(e)) from None


def _write(name: str, data: object) -> None:
    (OUT / name).write_text(json.dumps(data, indent=2, default=str))


def main(contract: Path, seed_filesystem: Path, snapshot: Path) -> int:
    try:
        call_args = judge_call_args()  # first: a bad setting fails before any work
    except ValueError as e:
        raise SystemExit(f"the judge's settings are invalid: {e}") from None
    OUT.mkdir(parents=True, exist_ok=True)
    res = grade(load_inputs(contract, seed_filesystem, snapshot), work_root=OUT / "judge", call_args=call_args)
    _write("grade.json", res.model_dump())
    try:
        _write("reward-details.json", reward_details(res))
    except Exception as exc:  # noqa: BLE001 - a readout Harbor can do without
        print(f"warning: could not write {OUT / 'reward-details.json'}: {exc}", file=sys.stderr)
    _write("grade_details.json", grade_details(res))
    print_result(res)
    reward = reward_json(res)
    if reward is None:
        print(f"no reward: the grade is {res.overall}, a fault in grading, not the agent's", file=sys.stderr)
        return EXIT_NO_REWARD
    (OUT / "reward.json").write_text(json.dumps(reward))
    print("reward.json:", json.dumps(reward))
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--contract", type=Path, required=True, help="the checks file (the task file less what no grade reads)"
    )
    parser.add_argument("--seed-filesystem", type=Path, required=True, help="the seed drive, the file delta's baseline")
    parser.add_argument("--snapshot", type=Path, required=True, help="the world's final_snapshot.tar.gz")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args(sys.argv[1:])
    raise SystemExit(main(args.contract, args.seed_filesystem, args.snapshot))

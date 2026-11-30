"""The results guide says what reward.json holds for each verdict, as score.py writes it."""

from __future__ import annotations

import re
from pathlib import Path

from coworker_bench.grader.score import GradeResult, reward_json

REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / "docs" / "results.md"

# Harbor's default retry exclude list (`RetryConfig.exclude_exceptions` in harbor/models/job/config.py
# at the pinned Harbor version). Any `--retry-exclude` replaces the whole list.
HARBOR_DEFAULT_RETRY_EXCLUDE = frozenset(
    {
        "AgentTimeoutError",
        "VerifierTimeoutError",
        "RewardFileNotFoundError",
        "RewardFileEmptyError",
        "VerifierOutputParseError",
        "ApiUsageLimitError",
        "AgentSafetyRefusalError",
        "AgentAuthenticationError",
        "ModelNotFoundError",
    }
)


def _bullet(text: str, verdict: str) -> str:
    start = text.index(f"\n- {verdict}")
    end = text.find("\n- ", start + 1)
    return " ".join(text[start : end if end != -1 else None].split())


def test_incomplete_writes_no_reward_and_the_readme_says_so():
    assert reward_json(GradeResult(overall="INCOMPLETE")) is None
    text = RESULTS.read_text(encoding="utf-8")
    assert "No `reward.json` is written" in _bullet(text, "INCOMPLETE")
    assert "INCOMPLETE scores 0" not in text


def test_void_means_the_world_did_not_run_as_written():
    reward = reward_json(GradeResult(overall="VOID", final_score=0.5))
    assert reward == {"reward": 0.0, "pass": 0.0, "void": 1.0, "partial_score": 0.5}
    void = _bullet(RESULTS.read_text(encoding="utf-8"), "VOID")
    assert "did not run as the task wrote it" in void
    assert "`partial_score`" in void and "`void` is 1" in void
    assert "gradable evidence" not in RESULTS.read_text(encoding="utf-8")


def test_ungraded_trials_are_explained_with_the_command_that_reruns_them():
    for text in (RESULTS.read_text(encoding="utf-8"),):
        flat = " ".join(text.split())
        assert "RewardFileNotFoundError" in flat and "counts it as 0" in flat
        assert "job resume -p ~/harbor-jobs/<job>" in flat
        assert "--filter-error-type RewardFileNotFoundError" in flat
        assert "--retry-include RewardFileNotFoundError --retry-exclude" in flat
        # The retry recipe keeps every other default exclude, so a bad key is still not retried.
        excluded = set(re.findall(r"--retry-exclude (\w+)", flat))
        assert excluded == HARBOR_DEFAULT_RETRY_EXCLUDE - {"RewardFileNotFoundError"}
        for name in ("grading_error.json", "grade.incomplete.json", "error.txt", "runHealth.reasons"):
            assert name in flat, name
    score = (REPO / "src" / "coworker_bench" / "grader" / "score.py").read_text(encoding="utf-8")
    assert "averaged in as a trial the agent lost" not in score

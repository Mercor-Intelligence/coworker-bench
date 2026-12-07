# Read and compare results

```bash
cb results ~/harbor-jobs
```

Pass one job's directory to list only that job. Example output:

```text
trial                                            verdict     reward
first-task__aaa                                  PASS        1.000
first-task__bbb                                  ungraded    -      judge down
```

A scored trial has `verifier/reward.json` and `verifier/grade.json` under its trial directory.
The reward is the fraction of graded checks passed. The separate `pass` value is 1 only if every
graded check passes. Read `grade.json` for the verdict, failed checks and the judge's reasons.

| Grade | Meaning | Files to check in `verifier/` |
|---|---|---|
| PASS | Every graded check passed. | `reward.json`, `grade.json` |
| FAIL | One or more checks failed. Partial reward can still be positive. | `reward.json`, `grade.json` |
| VOID | A run-health fault invalidated the trial. `cb results` shows it as ungraded. | `reward.void.json`, `grade.json` (see `runHealth.reasons`), `grading_error.json` |
| INCOMPLETE | At least one check could not be graded, or run health could not be determined. No reward is written. | `grade.incomplete.json`, `grading_error.json`, `error.txt` |

A crash or missing snapshot can also leave a trial ungraded without an incomplete grade.
Harbor records a missing reward as `RewardFileNotFoundError`. Its default mean counts it as 0.
That mean is not the benchmark's task-weighted pass rate.

## Verdicts

`reward.json` in a trial's `verifier/` folder is what Harbor scores. What it holds depends on the
verdict in `grade.json`:

- PASS or FAIL: `reward` is the share of graded checks passed, and `pass` is 1 only when every graded
  check passed.
- VOID: the world did not run as the task wrote it (an event that came due never fired, a coworker turn
  was lost, the world recorded a fault, the harness crashed, or the model provider failed), so the run
  measured nothing about the agent. The grader writes `reward.json` with `reward` and `pass` 0,
  `void` is 1, and `partial_score` keeps the checks' score; `test.sh` then withdraws it to
  `reward.void.json` and writes `grading_error.json`, so the trial is ungraded rather than scored 0.
- INCOMPLETE: the grade could not finish, or the run's health could not be read. No `reward.json` is
  written; `grade.incomplete.json` (the unfinished grade) and `error.txt` say why. A grader that
  crashes, or a run with no final snapshot, also leaves no `reward.json`; `error.txt` and
  `grading_error.json` say why.

## Retry missing rewards

For a job launched by `cb run`, run this from the repo root with the same provider keys.
Replace `<job>` with the job folder name. Keep the staged agent import path under the job's
original `--jobs-dir`:

```bash
PYTHONPATH="$HOME/harbor-jobs/coworker-bench-agent" \
  uvx --with "$PWD[agent]" harbor@0.24.0 job resume -p ~/harbor-jobs/<job> \
  --filter-error-type RewardFileNotFoundError
```

This reruns the matching trials. To retry during a direct Harbor run, add:

```bash
--max-retries 2 --retry-include RewardFileNotFoundError --retry-exclude AgentTimeoutError \
  --retry-exclude VerifierTimeoutError --retry-exclude RewardFileEmptyError \
  --retry-exclude VerifierOutputParseError --retry-exclude ApiUsageLimitError \
  --retry-exclude AgentSafetyRefusalError --retry-exclude AgentAuthenticationError \
  --retry-exclude ModelNotFoundError
```

Harbor's default exclusion wins over inclusion, and each custom exclusion list replaces the
default list. These flags preserve all of the defaults except missing rewards.

## Compare models

Keep the task set and revisions, simulated coworker and judge settings, budgets and number of
attempts the same. Record the repository commit, agent model and effort, and how many runs you
retried or excluded.

For pass@1, compute each task's fraction of scored trials with `pass: 1`, then average over tasks
with at least one scored trial. For three-replicate comparisons, use only tasks with three scored
trials: pass@3 measures whether at least one passed and pass^3 whether all three passed. Report how
many tasks contribute to each metric. Report partial reward separately if you use it.

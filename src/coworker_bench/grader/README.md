# grader

Scores a finished run. The input is the task file, the seed drive and the world's final snapshot.
The output is a verdict (PASS, FAIL, VOID or INCOMPLETE), a score, and the reward Harbor records.

A grade runs these steps, one module each:

| file | does |
|---|---|
| `inputs.py` | the task file, the seed drive and the snapshot, from paths the caller names |
| `run.py` | reads the run once: tool calls, messages and who received them, events that fired, sign-off time, files |
| `health.py` | whether the world worked (run health), and which events the agent's own sign-off cut off |
| `judge.py` | what the AI judge reads (prompt, world summary, the snapshot and seed drive on disk), and its answer per check |
| `score.py` | checks the judge's quotes, turns its answers into the verdict and score, applies run health, and builds reward.json |
| `grade.py` | `grade(inputs)`, which runs the steps above, and the command line |

The other files:

| file | does |
|---|---|
| `claude_code.py` | runs Claude Code headless; both the grade judge and the coworker-rules judge use it |
| `gateway.py` | the local endpoint that sends the judge's model calls through LiteLLM, so any provider's model works with its usual key |
| `judge_instructions.md` | how the judge grades: the one instructions file it reads, appended to its system prompt |

```bash
cb grade path/to/task/build --snapshot final_snapshot.tar.gz
```

Run health is part of the grade. A world that did not run as written makes the grade VOID. A world
whose records cannot say makes it INCOMPLETE. Neither is a score of the agent.

The coworker-rules judge checks each coworker turn against its rules. It runs by default, locally and
in Harbor packages, as one extra judge session per grade. `CB_RUN_HEALTH_COWORKERS=0` turns it off.

- A coworker's rule break is consequential only when the judge names a check of the task and a real
  call of the agent that acted on it.
- A consequential break flags the run with a "Could affect the grade" warning and a
  `coworkerConsequential` list. It does not void the run.
- A break with no check or no real agent call is not consequential.
- A move whose coworker sent nothing is reported as `not-sent`, also without voiding the run.
- A missing or altered fixed line still voids the run.

The coworker-rules judge can fail, not finish, or return a grid that does not cover every turn and
rule exactly once. Then the coworker rules are unknown. Run health records why in
`coworkers_unknown` and adds a warning. The grade is unchanged, because a judge that answered could
only have added warnings.

Run health is unknown, and a PASS or FAIL becomes INCOMPLETE with no score, only when a record the
verdict needs is damaged or missing, or cannot say when the agent left. Those records are the run
end and the coordinator's timeline.

Checks on a task before it runs live in `src/coworker_bench/check/` (`cb check`).

# task

What a task is. A task is one JSON file, `task.manifest.json`; this package is its data model.

- `model.py`, `vocab.py`: the task file: the agent being tested, the people and how they relate
  to the agent, the apps, scheduled events, the checks and the gold path.

  The task file carries its prompts as text. `targetAgent` sets exactly one of two texts, each sent
  word for word.
  - `agentInstructions` is the usual one, and the example task uses it. It is the agent's whole
    instructions, sent as its first user turn and nothing else. There is no system prompt and no
    generated kick-start, so the instructions must say who the agent is, its position and address,
    and where its seat folder is.
  - `systemPrompt` still works. It is the agent's whole system prompt. The agent's first user turn,
    the kick-start (position, identity, seat folder), is then generated from the task.

  `coworkerSystemPrompt` is the part of the system prompt every coworker shares. It must contain
  `{files}`, `{persona}` and `{instructions}`, once each, which the world fills per coworker. A
  coworker's own `vca.systemPrompt` replaces it for that coworker. Any other `{name}` fails
  `cb check`.
  A check can list up to three unique `dimensions` labels. They have no order and default to an
  empty list. The compiler, world and grader do not use them.
- `shared.py`: building blocks and validators the model is made from.
- `cast.py`: who says what in the world, read once for the compiler, the validators and the grader.
- `loader.py`: loads a task file into the model.
- `identity.py`: turns a person's id into a display name and mail address.
- `tool_catalog.py` and `tool_catalog.json`: which app tools exist, the server name each app runs
  under, and what each tool accepts. The JSON ships with the package; `tool_catalog_build.py`
  regenerates it from the tool-surface freeze (`tests/tool_surface/golden/`) and the apps' code.
- `tool_vocabulary.py`: the coordinator's own verbs (`wait`, `reply`, ...) and the regex that matches
  the mail and chat write tools. Those tools' names come from the world contract, in `envelope.py`.
- `time_model.py`: checks a task's time settings.
- `revision.py`: which revision of a task a build was compiled from (stamped into every build).

A person's `occupation` can carry an O*NET title and code. These come from the
[O*NET database](https://www.onetcenter.org/database.html) (USDOL/ETA, used under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).

The compiler (`src/coworker_bench/compiler/`) turns a task file into a world; the grader
(`src/coworker_bench/grader/`) scores a run against its checks.

```bash
cb check path/to/task
```

## Gold and fork leaves

`goldExecution` holds the task's leaves: one `gold` leaf that does the task the intended way, and any
number of `fork` leaves that each take one wrong path. Every leaf scripts the target agent and, where
the task needs it, the coworkers, and declares what it must get in `expected`: an `overall`
(`PASS`, `FAIL` or `VOID`) and the `failedChecks` it fails. The gold leaf expects `PASS` and no failed
check; a fork expects `FAIL` with the checks it breaks, or `VOID`.

`cb compile` and `check` validate each leaf's shape and tool calls. Harbor packages and
runs only the gold leaf. To run every leaf, use:

```bash
cb gold path/to/task               # replay each leaf, grade it, compare it with `expected`
cb gold path/to/task --no-judge    # no key; the judge-graded checks are reported as not run
```

It plays each leaf in a booted world and grades its final snapshot as `cb grade` does, with the
judge settings in `src/coworker_bench/versions.py`. It exits non-zero when the gold does not pass, or
when a fork's verdict or its set of failed checks differs from what the leaf declares.

With `--no-judge` it calls no model. It checks that each leaf replays to a snapshot and that run
health agrees with the leaf: a leaf that expects `VOID` must be void, and any other must not be. It
leaves the verdict and `failedChecks` uncompared. Run it again after any change to a leaf, a check or a
coworker.

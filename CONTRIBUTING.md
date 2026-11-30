# Contributing to Coworker Bench

Thanks for helping. This page says how to set up, how to run the tests, and the two rules every
change follows.

License: Apache-2.0. See [LICENSE](LICENSE).

## Set up

Set up the command with the [quickstart](README.md#quickstart).

The repo has several separate environments, each with its own lock:

| folder | environment |
|---|---|
| the root (`pyproject.toml`) | task, compiler, grader and harbor |
| `runtimes/environment/` | the world: gateway, coordinator, clock |
| `runtimes/agent/` | the agent loop |
| `src/coworker_bench/environment/apps/<app>/` | each app the agent works in |

Change a dependency in the environment that uses it, and run `uv lock` in that folder.

## Run the tests

The core tests (task, compiler, grader, harbor, environment, agent):

```bash
PYTHONPATH=src uv run -q --frozen --with pytest python -m pytest -q tests/ \
  --ignore=tests/apps --ignore=tests/tool_surface -p no:cacheprovider
```

Some tests need the world's runtime or the agent's runtime, and skip themselves in the core env
(`pytest.importorskip("fastmcp")` or `pytest.importorskip("langfuse")`).
`.github/scripts/which_tests.py runtime <module>` lists them. Run them in that runtime's env:

```bash
(cd runtimes/environment && uv sync --frozen --no-dev)
PYTHONPATH=src uv run --frozen --no-sync --project runtimes/environment --with pytest \
  python -m pytest -q $(python3 .github/scripts/which_tests.py runtime fastmcp) -p no:cacheprovider

(cd runtimes/agent && uv sync --frozen --no-dev)
PYTHONPATH=src uv run --frozen --no-sync --project runtimes/agent --with pytest \
  python -m pytest -q $(python3 .github/scripts/which_tests.py runtime langfuse) -p no:cacheprovider
```

An app's tests (`tests/apps/test_<app>.py`) run in that app's env. The spreadsheets tests need
LibreOffice (`soffice` on `PATH`; on Debian or Ubuntu, `apt-get install libreoffice-calc
libreoffice-core`). [src/coworker_bench/environment/apps/README.md](src/coworker_bench/environment/apps/README.md#system-tools) lists what each app needs.

```bash
cd src/coworker_bench/environment/apps/<app> && uv sync -q --frozen
uv run -q --frozen --with pytest python -m pytest -q ../../../../../tests/apps/test_<app>.py -p no:cacheprovider
```

The freeze checks (Rule 1 below) run in a Debian container, the world image's OS:

```bash
docker run --rm --privileged -v "$PWD:/src" debian:trixie-slim sh /src/.github/scripts/freeze_in_world_os.sh
```

To run one of them, or regenerate a golden, see [tests/tool_surface/README.md](tests/tool_surface/README.md).

A bug fix comes with a test that fails on the old code and passes on the fix.

## Checks to run before a pull request

Run four checks before you propose a change: `lint`, `docs`, `test` and `freeze`.

`lint`: ruff's lint rules and its format check. The rules, the line length
(120) and each ignored rule's reason are in `[tool.ruff]` in `pyproject.toml`:

```bash
uvx ruff@0.16.5 check .
uvx ruff@0.16.5 format --check .
```

To fix what ruff can fix, run `uvx ruff@0.16.5 format .` and `uvx ruff@0.16.5 check --fix .`.

`docs`: every relative link in a Markdown file points at something in the repo:

```bash
python3 .github/scripts/check_doc_links.py
```

`test`: the core tests, the world-runtime and agent-runtime tests, and each app's tests,
as in [Run the tests](#run-the-tests). It also fails if a test skipped in the core run
ran nowhere else (`which_tests.py skips` and `own-skips`). The app list comes from
`python3 .github/scripts/which_tests.py apps`, and LibreOffice is installed before the app tests.
Each app whose tools are kit tools (`python3 .github/scripts/which_tests.py conformance`) also runs
the conformance cases in `tests/apps/conformance`, and must have an adapter there.

`freeze`: the `docker run` command above.

## Rule 1: the agent's view does not change unless you mean it to

What the agent and the coworkers see moves scores. That is every tool's name, description, input
and output schema, the order tools are listed in, the error text a tool returns, and each MCP
server's name and instructions. A registered tool function's docstring is its description.

The freeze checks record all of it in `tests/tool_surface/golden/`:

- `freeze.py`: each app's tools and error messages.
- `gateway_freeze.py`: the full tool list through the gateway, for the agent and for a coworker.
- `scripted_run.py`: two whole runs without a model, and every file they produce.

Run them before and after your change, with the `docker run` command in [Run the tests](#run-the-tests).
A golden changes only on purpose: regenerate it with `--write` in the same commit
([tests/tool_surface/README.md](tests/tool_surface/README.md) says how), and say in the pull request
why the agent should see something new.

## Rule 2: say when a change can move a score

Keep how a task runs, fails and scores the same unless the behavior is a bug.
A change can move a score when it changes a tool or app surface, world behavior (including the
clock, wakes, deliveries, events, day end or stored state), the agent loop's limits, retries or
result shaping, or the grade. See Rule 1 for surface goldens.

Put "(changes scores)" in the pull request title when a change can move a score. Write
"Changes scores: yes" in the description and say:

- what triggers the change;
- what happened before;
- what happens now;
- why the new score is the right one.

For other changes, write "Changes scores: no" in the description and say why.

The judge's instructions (`src/coworker_bench/grader/judge_instructions.md`), its brief and world
summary (`src/coworker_bench/grader/judge.py`) and its reply schema count too, because the judge reads
them word for word.

## Code style

[CLAUDE.md](CLAUDE.md) holds the house conventions that reviewers, human and AI, check a pull request
against: how names, comments, tests and docstrings are written, the result envelope, where each kind of
change goes. The short version:

- Fix the cause, readably. Rewriting a messy function is welcome.
- Comments say why, in plain words. Say what the code does now, not what it used to do.
- Keep company names, people, ticket ids and internal hosts out of code, comments and tests.
- ruff formats the code and checks its lint rules (see [Checks to run before a pull request](#checks-to-run-before-a-pull-request)). Run
  `uvx ruff@0.16.5 format .` and `uvx ruff@0.16.5 check .` before you push. A `# noqa` comment names
  the rule and says why.

## Conduct and issues

Everyone who takes part follows the [code of conduct](CODE_OF_CONDUCT.md). To report a bug, or a check
that graded a run wrong, open an issue from one of the templates. Report a security problem privately,
as [SECURITY.md](SECURITY.md) says.

## Run your own agent

See [docs/your-own-agent.md](docs/your-own-agent.md) for running any MCP-capable Harbor agent
against a packaged task.

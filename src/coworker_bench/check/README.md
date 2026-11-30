# check

Checks a task before anyone runs it. One entry: a task folder and a level in, findings out.

```bash
cb check path/to/task                  # level static (the default)
cb check path/to/task --level manifest # the task file only
```

A task that declares forks is also checked by running them. `cb gold` is the one command
here that boots the world:

```bash
cb gold path/to/task               # replay every leaf, grade it, compare it with `expected`
cb gold path/to/task --no-judge    # no key: replay and check run health, judge checks not run
```

`gold` runs the task's own code: the world runs the task's `container_setup.sh` as root, and the
leaves' scripted code-tool calls run too. Run it only on a task you trust, or in a throwaway VM. It
runs in a container and needs no extra privileges there. Outside a container it refuses to run unless
you pass `--i-trust-this-task`, because the task's code would then run on your machine as you.

Each leaf needs empty `/filesystem` and `/.apps_data`. With root and the right to use `unshare -m`
and `mount` (`CAP_SYS_ADMIN`), each leaf's world gets fresh private roots. Without them `gold` uses
the container's own roots, but only when they are empty, and it clears them after each leaf.

## Run `cb gold`

`gold` boots the world, so it runs inside the substrate image, where `/app` holds the world's
runtime, its apps and their venvs. That image does not hold the task, compiler and grader code
`cb` itself needs, so the command below copies that code in from the repo and installs the root
library set inside the container. Build the substrate first (the root README's
[Build the images](../../../README.md#build-the-images)), then, from the repo root:

```bash
docker run --rm --security-opt no-new-privileges -v "$PWD:/src:ro" coworker-bench-substrate:local sh -ec '
  cd /src
  for part in src/coworker_bench/*; do
    case "$part" in */environment|*/agent) ;; *) cp -a "$part" /app/src/coworker_bench/ ;; esac
  done
  UV_PROJECT_ENVIRONMENT=/tmp/cb uv sync -q --frozen --no-dev
  PYTHONPATH=/app/src /tmp/cb/bin/python -m coworker_bench.cli gold examples/first-task --no-judge'
```

On the example it prints `1 of 1 leaves match`. The repo is mounted read-only, and `/filesystem` and
`/.apps_data` are the container's own, so nothing on your machine is written or cleared. The world
and the agent loop run from the image's copy of `src/coworker_bench/environment/` and
`src/coworker_bench/agent/`, so build the substrate again after changing either. To grade with the
judge, drop `--no-judge` and pass the judge's key into the container (`-e FIREWORKS_API_KEY` for the
default judge; see the root README's [Keys](../../../README.md#keys)).

The recipe downloads the root library set on each run and needs about 3 GB of free disk. Behind a
proxy, pass `HTTPS_PROXY` and your CA bundle into the container.

```python
from coworker_bench.check import check_task

findings = check_task(task_dir, level="static")
```

| file | asks | level |
|---|---|---|
| `manifest.py` | does the task file match the data model and its rules? | manifest |
| `grounding.py` | does every file a check names exist in the world? | static |
| `fairness_lint.py` | does the task have one of the known ways to be unfair? | static |
| `chat_rules.py` | will the chat app take every scripted chat line, and can every chat trigger fire? | static |
| `calendar_rules.py` | can the calendar app honor every scripted call and calendar seed? | static |
| `file_rules.py` | can the world honor every filesystem space and every coworker's scripted file call? | static |
| (compile) | does the task compile, gold scripts included? | static |
| `../compiler/trigger_lint.py` | can every scheduled event's trigger fire? | static |
| `decoaching.py` | does anything the agent can read give away a graded answer? | static |
| `gold.py` | does the gold leaf pass, and does each fork get the verdict and failed checks it declares? | (separate command, boots the world) |

Errors block authoring; warnings and notes do not. Nothing here runs when a task runs or is graded.
This package imports `task/` and `compiler/`; neither imports it.

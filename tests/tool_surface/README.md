# Tool-surface freeze

`golden/<app>.json` is what each app server shows a caller: the MCP handshake (server name, version,
instructions, capabilities), every tool's name, description and input/output schema, the order tools are listed in, and the error
text each tool returns when called without its required arguments. Each app is launched with the env
compile gives it (`src/coworker_bench/compiler/apps.py`) and the way the gateway launches it
(`src/coworker_bench/environment/gateway/services.py`).

Cleaning up `src/coworker_bench/environment/apps/` or `src/coworker_bench/{environment,agent}/` must
not change any of this, because the agent and the coworkers read it and it moves scores. A change that is meant to alter
the surface regenerates `golden/` in the same commit, so the diff is reviewed.

## Run all three

The one command that runs all three checks, on any machine with Docker, from the repo root:

```bash
docker run --rm --privileged -v "$PWD:/src" debian:trixie-slim sh /src/.github/scripts/freeze_in_world_os.sh
```

It installs what the world image installs, stages `/app` inside the container, and runs
`freeze.py`, `gateway_freeze.py` and `scripted_run.py` in turn. `--privileged` is there because
`gateway_freeze.py` uses `unshare -m`. It takes a while: the container installs LibreOffice and a
venv per app before the first check runs.

## Run one check, or regenerate a golden

Do this inside a Linux container as root, never on your own machine, because the steps write to
`/app`, `/filesystem` and `/.apps_data`. Start one from the repo root:

```bash
docker run --rm -it --privileged -v "$PWD:/src" debian:trixie-slim bash
```

Inside it, stage `/app` the way `.github/scripts/freeze_in_world_os.sh` and
`docker/substrate.Dockerfile` do:

```bash
apt-get update
apt-get install -y --no-install-recommends build-essential ca-certificates coreutils curl \
  fonts-liberation gcc git libc6-dev libreoffice-calc libreoffice-core libsqlite3-dev netcat-openbsd nodejs \
  npm passwd poppler-utils python-is-python3 python3-pip python3.13 python3.13-dev python3.13-venv socat util-linux
rm -f /usr/lib/python3*/EXTERNALLY-MANAGED
python3 -m pip install uv==0.13.5
export UV_PYTHON=/usr/bin/python3.13 UV_PYTHON_DOWNLOADS=never
cd /src
mkdir -p /app/src/coworker_bench /app/lib /filesystem /.apps_data
cp -a src/coworker_bench/environment src/coworker_bench/agent /app/src/coworker_bench/
cp -a runtimes /app/
ln -s /app/src/coworker_bench/environment/apps /app/apps
(cd /app/runtimes/environment && uv sync --frozen --no-dev)
(cd /app/runtimes/agent && uv sync --frozen --no-dev)
for d in /app/apps/*/; do [ -f "$d/pyproject.toml" ] && (cd "$d" && uv sync --frozen --all-extras --no-dev); done
gcc -shared -fPIC -O2 -o /app/lib/sandbox_fs.so /app/apps/code/sandbox_fs.c -ldl -lpthread
python3 -m pip install -r /app/apps/code/agent-requirements.txt   # what the agent's code can import
export UV_NO_SYNC=1 UV_NO_DEV=1
```

Then run any check with the world's Python:

```bash
PY=/app/runtimes/environment/.venv/bin/python
$PY tests/tool_surface/freeze.py            # check; exit 1 with a diff on any change
$PY tests/tool_surface/freeze.py mail chat  # some apps only
$PY tests/tool_surface/freeze.py --write    # regenerate golden/
```

The servers run from `/app`, so re-copy the app you edited
(`cp -a src/coworker_bench/environment/apps/<app> /app/apps/`) before checking again. Inside the world
image itself, `/app` is already staged, so use `/app/runtimes/environment/.venv/bin/python` there.

## Through the gateway

`gateway_freeze.py` starts the world's process on `fixtures/larkspur-proof-run`, a compiled task with
files, mail, chat, calendar, code, three coworkers and one timed move. The world boots itself from
that directory. The check records `golden/gateway.json`: the tool list as the agent sees it (no
bearer, and `target_agent`) and as a coworker sees it (`dana_vca`). This golden holds the gateway's
`<server>_<tool>` prefixes and the coordinator's per-caller tools and descriptions. Only
`tools/list` is called, so no coworker wakes and no model is called. Each run re-executes itself
under `unshare -m` with empty tmpfs `/filesystem` and `/.apps_data`, so no run sees another's world
(needs root, as in the container).

```bash
$PY tests/tool_surface/gateway_freeze.py            # check
$PY tests/tool_surface/gateway_freeze.py --write    # regenerate golden/gateway.json
```

## A whole run, without a model

`scripted_run.py` freezes two whole runs without a model, in `golden/scripted_run.json`: each one's
trajectory and the final snapshot `/data/finalize` writes (every member and its content). In the
first, the agent runner's `scripted_agent` plays a fixed script through the fixture world: file,
mail, chat and calendar reads and the error paths (a bad argument, a missing file, an unknown tool,
a sandbox denial). That covers the runner, the gateway, the coordinator in front of each call, the
apps and the code sandbox. In the second, the agent mails a coworker made scripted for the run, waits
and signs off. That covers delivery, the wake, the coworker's prompt and its run, and sign-off.
Values minted per run (ids, wall-clock times, pids) are masked. The simulated clock is not. It needs
`/app/runtimes/agent` synced too.

```bash
$PY tests/tool_surface/scripted_run.py            # check
$PY tests/tool_surface/scripted_run.py --write    # regenerate golden/scripted_run.json
```

## The fixture world

`fixtures/larkspur-proof-run` is a small made-up world: an invented print shop, invented people and
`.example` addresses. It is compiler output. Its source is the repo's example task,
`examples/first-task/`. Change that and run `./rebuild_fixture.sh`. Never edit the fixture by hand.
`tests/test_examples.py` fails while the fixture and a fresh build of the example differ. A rebuilt
fixture changes what both checks record, so regenerate `golden/gateway.json` and
`golden/scripted_run.json` in the same commit and review the diff.

None of the three covers what a model does with any of this.

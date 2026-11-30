# environment

The world a task runs in: one process that serves every app to the agent and plays the coworkers.

- `server.py`: the FastAPI app. At startup it boots the world from `CB_WORLD_DIR` (a compiled
  task) and reports `/health` 200 once the world is ready. It serves every app at `/mcp` and writes
  the final snapshot on `POST /data/finalize`.
- `boot.py`: the boot order (seed files, start the apps, start the coordinator, run the task's setup
  hook) and the final snapshot.
- `gateway/`: the app processes and the single MCP endpoint in front of them, with the coordinator's
  middleware on every call. `services.py` runs each app in `apps/`, next to this file, as a
  long-lived HTTP service.
- `coordinator/`: the coworkers, the simulated clock, scheduled events and message deliveries.

Its dependencies are locked in `runtimes/environment/`. The image recipe is
`docker/substrate.Dockerfile`.

## Run a world by hand

The world expects the image's layout. Each app starts from `/app/apps/<app>`, a symlink to the copy
above under `/app/src`. The agent's files are in `/filesystem`, and app data is in `/.apps_data`. So
the world runs only inside the substrate image, or on Linux as root with `/app` staged.

The simple way is the substrate image (`docker/substrate.Dockerfile`, built as in the
[README](../../../README.md#build-the-images)). Its default command starts the world from
`/app/world`, so mount a compiled task there:

```bash
cb compile <task>
docker run --rm -p 127.0.0.1:8080:8080 -v "$PWD/<task>/build:/app/world" -e CB_WORLD_LOGS=/app/world-logs \
  coworker-bench-substrate:local
```

`/health` answers 200 once the world is ready, and the apps are at `http://localhost:8080/mcp/`.

The world boots without any key. A coworker calls its model only when it wakes, and that call
needs the model's provider key in the container (pass it with `-e`). The coworkers' model is the one
in the compiled `coordinator_state/config/config.json` (`VCA_MODEL` in
`src/coworker_bench/versions.py`, DeepSeek on Fireworks, so `FIREWORKS_API_KEY`). The call goes through
LiteLLM, so another model needs only its own provider's key. `CB_VCA_MODEL`, when set, replaces it for
every coworker.

Without Docker, stage `/app`, `/filesystem` and `/.apps_data` as root, the way
[`tests/tool_surface/README.md`](../../../tests/tool_surface/README.md) does, then:

```bash
CB_WORLD_DIR=/path/to/<task>/build CB_WORLD_LOGS=/tmp/world-logs PYTHONPATH=/app/src \
  /app/runtimes/environment/.venv/bin/python -m uvicorn coworker_bench.environment.server:app --port 8080
```

The coordinator reaches the gateway at the port in `PORT` (default 8080). If you pass uvicorn a
different `--port`, set `PORT` to the same number.

## Trust model

The world believes who a call says it is from only when the call comes from inside the world's own
container. It checks no secret. The check is where the call came from.

### Who is inside

Every caller that may speak for someone other than the agent runs in the world's container:

- each coworker's turn is a process the coordinator starts there, and it dials the gateway at
  `http://127.0.0.1:$PORT/mcp/` (`coordinator/utils.py`, `get_mcp_gateway_url`);
- the coordinator's own calls (scheduled events, the messages it sends for a coworker) go through an
  in-memory client in the world's process, with no HTTP request of their own;
- the entrypoint script's last-resort `/data/finalize` dials `127.0.0.1`, and so does the reference
  agent's harness when it reports how the run ended (it runs `curl` in the `world` service).
- the reference agent's harness reads the coworkers' turns from `GET /data/coworkers` the same way,
  once the final snapshot is written (the world has quiesced); from any other address, or before
  then, the route refuses, so the agent's container never reads a coworker's turn, and nobody reads
  one mid-flight (`coordinator/coworker_record.py`).

So a call over loopback, or one with no HTTP request, is inside (`utils/peer.py`). A call from any
other address is outside. That includes the agent's container (`main` under Harbor), which reaches
the world on the compose network. This holds while the world has its own network namespace, as the packaged compose file gives
it.

### What the world trusts

`_get_actor_id_from_context` in [the coordinator's middleware](coordinator/middleware.py) decides
who made each call. A call from outside the world's container is `target_agent`, whatever it says.
For a call from inside, it takes the first of these that is present:

1. The call's MCP `_meta.actor_id`. Any non-empty string is accepted.
2. The `Authorization: Bearer` token, if it is a known id: `target_agent`, `coordinator`, an id that
   starts with `coordinator__`, or a coworker's id. The token is the actor id itself.
3. Neither: the caller is the agent being tested, `target_agent`.

The other `_meta` keys the world sets on its own calls (`cb_verb_dispatch`, `cb_event_id`) read as
absent on a call from outside, too.

The gateway passes the caller on to the app it forwards the call to:

- chat, calendar, mail and code get a top-level `caller_actor_id` argument, set by the gateway over
  any value the caller sent (`world_contract.caller.STAMPED_SERVERS`). No tool declares it; the app
  takes it off before checking the call's arguments (`app_kit.caller.CallerMiddleware`). A call with
  no stamp is refused `no_caller`, and so is one whose id the app does not know. Chat and mail check
  their directories, and calendar and code check the world's cast (`app_kit.caller.in_cast`).
- filesystem and spreadsheets read the `Authorization: Bearer` header the gateway sets, and resolve
  paths through that caller's mount table.

A caller inside the world is also believed on two more points:

- `coordinator` and every id that starts with `coordinator__` get the coordinator's rights.
- A call whose `_meta` has `cb_verb_dispatch: true` counts as the world acting on itself. The world
  sets it on its own calls for scheduled events and on the messages it sends for a coworker.

### What a caller could forge

Only a process inside the world's container can set these fields and be believed. Every app listens
on `127.0.0.1` only, on a port the gateway picks (`gateway/services.py`), so a caller outside cannot
go around the gateway either.

Code the agent runs with the code tool runs inside, but cannot reach the gateway or the apps. Each
call runs under a seccomp filter (`apps/code/utils/call_reaper.py`) that makes `socket()` fail for
every family but `AF_UNIX` and `AF_NETLINK`. The world's port, the apps' loopback ports and
`/data/finalize` are out of reach, and so is everything else on the network. The agent reaches the
world only through the gateway, by tool calls.

The filter needs no privilege and no container capability. It covers static programs and raw system
calls, and every program the code starts inherits it. If it cannot be installed, the code tool
refuses to run a command instead of running it with the network.

Because the world runs as root, each call also runs as a dedicated unprivileged user (`sandbox`, uid
10001) with no capabilities. That user cannot open the memory of any other process of the world, so
code cannot be injected into a process that has the network. The call's working folder is handed to
that user before each call. If the world is not root, the call runs as the world's user, and only the
server and the reaper are protected (they mark themselves non-dumpable). The same sandbox
(`apps/code/sandbox_fs.c`, loaded with `LD_PRELOAD`) blocks a list of file paths.

`LD_PRELOAD` does not stop a direct system call, so file modes are what keep that user away from the
world's private files. App data (`/.apps_data`), the compiled world (`/app/world`) and `/root` are
0700, the gateway's log (`/app/gateway.log`, which holds the coworkers' briefs and every tool result)
is 0600, and the final snapshot is written 0600 into the shared log folder. That user can write the
shared drive, so it could swap a file or folder there for a symlink while an app (running as root)
works on it. The file apps therefore open a checked path through `mcp_tenancy`'s `open_in_root` and
its relatives, which go one folder at a time from the caller's root and follow no symlink that leads
out of it.

The built-in agent loop never sets `_meta.actor_id` or any `cb_*` key. As the agent being tested, it
sends no bearer token. As a coworker, it sends the coworker's id, which the world passes to it.

### What forging would let a caller inside do

- **Act as a coworker.** A call that names a coworker's id is recorded as that coworker. Mail and
  chat messages go out in the coworker's name. Mail and chat reads show that coworker's
  inbox and channels.
- **Act as the coordinator.** A call that names `coordinator` or a `coordinator__` id is recorded
  as the world's own action.
- **Act after the day ends.** After the agent signs off or its day ends, the world refuses the
  agent's writes. A call with `cb_verb_dispatch: true` skips that refusal. A call that names any
  actor other than `target_agent` also skips the after-the-day refusal.

### What this means for results

A call from the agent's container cannot forge identity, because the world reads it as the agent's.
The benchmark still assumes the agent's harness does not try. A run where it does is not a valid
result. [Run your own agent](../../../docs/your-own-agent.md#your-agent-must-not) lists the rules for
an agent's harness.

### The gold world's harness header

A world booted for Harbor's oracle (`CB_WORLD_GOLD`) plays a scripted cast written for the gold
answer, and a run in it by any other agent is VOID. The world tells the two apart by the
`X-Coworker-Bench-Harness` header on the target's calls (`scripted_agent` for the oracle's driver).
Any caller can send that header, so it guards against a mistake, such as a gold world left set for
a real agent's run. It is not access control. The mistake is also refused before the run starts:
`cb run` refuses `CB_WORLD_GOLD` for any agent but the oracle, and so does the reference agent.

### How to check a run

The call log records the actor of every call. It is
`.apps_data/.coordinator/checkpoint_observations/mcp_calls.jsonl` in the run's final snapshot. Count
the calls by actor:

```bash
tar -xzOf final_snapshot.tar.gz .apps_data/.coordinator/checkpoint_observations/mcp_calls.jsonl \
  | jq -r '.actor_id' | sort | uniq -c
```

The agent's own calls are recorded as `target_agent`. The log holds the actor the world resolved, so
a forged call is recorded under the name it claimed. Each call under a coworker's or the
coordinator's name should match a coworker's turn or a scheduled event.

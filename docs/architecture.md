# Architecture

This page explains how one run of Coworker Bench works, from the task file to the reward. Each section
names the files that do the work, so you can read the code next. The [glossary](glossary.md) defines
the project's own words, such as seat, coworker, leaf and freeze.

## The run in one picture

```mermaid
flowchart LR
    subgraph main["agent container (main)"]
        A["agent loop<br/>(the agent being tested)"]
    end
    subgraph world["world container"]
        G["gateway at /mcp"]
        M["coordinator middleware<br/>identity, call log, clock"]
        P["apps<br/>mail, chat, calendar,<br/>files, spreadsheets, code"]
        C["coworker turns<br/>(agent loop processes)"]
        F["/data/finalize"]
        S[("final_snapshot.tar.gz")]
        G --> M --> P
        C -- "tool calls over loopback" --> G
        F --> S
    end
    subgraph verifier["verifier container"]
        R["grader and AI judge"]
        W["reward.json"]
        R --> W
    end
    A -- "MCP tool calls" --> G
    A -. "sign_off, or the run stops" .-> F
    S -- "collected by Harbor" --> R
```

## The three containers

A packaged task runs as three containers, each built on its own image. The split decides who can read
what. `src/coworker_bench/harbor/package.py` lays out the package along these lines, and
`src/coworker_bench/harbor/templates/docker-compose.yaml` wires the first two together.

| container | holds | can read | cannot read |
|---|---|---|---|
| world (`world` service) | the apps, the gateway, the coordinator, the coworkers' briefs and the seed data | everything in the world | the task's checks and gold answer: they are not in this image |
| agent (Harbor's `main` service) | the agent image: Python, Node, `curl` and the agent loop. The reference agent runs on the host and relays its tool calls through it; another agent installs itself in it | only what the world's tools return | the world's files, the coworkers' briefs, the checks |
| verifier (Harbor's test container) | the grader, the AI judge, the checks (`tests/checks.json`), the judge's brief and the seed drive | the final snapshot, after the agent's container is gone | the world's apps and coordinator code |

Some facts that follow from this split:

- The agent reaches the world only at `http://world:8080/mcp/`, through tool calls. It holds nothing of
  the task but its opening prompt.
- The world writes the final snapshot into a shared folder. The agent's container mounts that folder
  read-only, and the snapshot file is readable only by root.
- Code the agent runs with the code tool runs inside the world, as an unprivileged user with no
  network. The [trust model](../src/coworker_bench/environment/README.md#trust-model) gives the details.
- The verifier holds the few world files the grader imports to read a run, and none of the world's
  apps. [docker/README.md](../docker/README.md) lists them.

## One tool call, start to finish

Take the agent sending a mail.

1. **The agent calls a tool.** The agent loop (`src/coworker_bench/agent/utils/mcp.py`) sends an
   MCP call, such as `mail_server_send_mail`, to the gateway. MCP is the Model Context Protocol, the
   standard way an agent calls tools. The call's `_meta` carries what the agent's last turn cost: its
   output tokens and how long the model took (`agent/utils/sim_time.py`).
2. **The gateway takes it.** `environment/server.py` serves one MCP endpoint at `/mcp`.
   `environment/gateway/gateway.py` puts a proxy in front of every app. Each app runs as its own local
   HTTP service on `127.0.0.1` (`gateway/services.py`), so nothing outside the world can call an app
   directly.
3. **The middleware decides who is calling.** `CoordinatorToolCallMiddleware` in
   `environment/coordinator/middleware.py` runs on every call. A call from outside the world's
   container is always the agent being tested (`target_agent`). Only a call from inside may name a
   coworker or the coordinator.
4. **The middleware charges the clock.** For the agent's calls, it first moves the simulated clock by
   the time the agent spent thinking (`charge_reasoning_time`). Anything that comes due in that time
   happens now, before the call is served.
5. **The middleware checks the day.** After the agent signs off, or the clock passes the end of the
   day, a call that writes is refused. Reads still work (`coordinator/day_end.py`).
6. **The app runs the tool.** For chat, calendar, mail and code, the middleware adds the caller's id as
   a `caller_actor_id` argument. The file apps get it in the `Authorization` header instead.
7. **The app answers with the result envelope.** Every app answers in the same shape
   (`apps/_shared/world_contract/world_contract/envelope.py`):
   - a call that took effect: `{"ok": true, "data": {...}, "error": null}`;
   - a call that did not: `{"ok": false, "data": null, "error": {"code", "message", "field"}}`, sent as
     an error result whose text is `Error (<code>): <message>`.
   A write's `data` holds `id` (what it created or changed) and `changed`.
8. **The middleware records the call.** It appends the call, its actor and its outcome to the call log,
   `.apps_data/.coordinator/checkpoint_observations/mcp_calls.jsonl`. A mail or chat message that took
   effect is turned into deliveries, which may wake a coworker (see the next section). Then the clock
   moves again by the time the tool took (`charge_tool_time`).
9. **The agent gets the result.** If messages reached the agent while the call ran, they are added to
   the result as one more text block that starts with `[inbox]`.

The coordinator also adds four tools of its own to the agent's list: `wait(seconds)`, `await_next`,
`sign_off` and `get_time`. They move or read the clock and never reach an app.

## Coworkers and the simulated clock

Coworkers are the other people in the world. Each one with a `vca` block is played by a model. VCA
means virtual coworker agent.

### The clock

The clock is simulated (`environment/coordinator/clock.py`). It stands still between calls and moves
only when the coordinator moves it:

- by the agent's thinking time and tool time, on each of the agent's calls;
- by `wait(seconds)`, which lets time pass;
- by `await_next`, which moves it until something reaches the agent or the day ends.

When the clock moves, it stops at each moment something is due on the way: a scheduled event, a
coworker's move, or a coworker's reply to a message (`_advance_and_settle` in
`environment/coordinator/runtime.py`). Whatever is due runs there, before the clock goes on. The clock
never passes the task's end of day.

`wait(seconds)` reports the current time and how many seconds passed. It includes new deliveries
when there are any, and gives the status and reason when the day ends. If the clock is not simulated,
it returns `no_virtual_clock`.

### How coworkers take turns

A coworker acts only when something wakes it:

- **A message from the agent.** When the agent's mail or chat message reaches a coworker, the
  coordinator schedules that coworker to wake 30 simulated seconds later, by default
  (`wake_delay_seconds`, set by `_process_deliveries`). Messages from one coworker to another are recorded but wake no one.
- **A scheduled move or event.** The task file can make a coworker act at a set time, or after the
  agent does something.

Each wake is one turn. The coordinator starts the agent loop as a separate process inside the world,
calling the gateway over loopback under the coworker's id (`_run_coworker_turn` in
`coordinator/runtime.py`). The turn's prompt holds everything that reached the coworker since its
last turn. A coworker runs one turn at a time. A turn that fails before it sends anything is tried
again.

A coworker is either:

- **adaptive**: the agent loop calls a model (`agent/loop_agent/`), which decides what to do; or
- **scripted**: the loop replays recorded calls instead of calling a model (`agent/scripted_agent/`).
  Gold runs and the freeze checks use scripted coworkers.

While a coworker's turn runs, the agent's call that moved the clock waits for it. So the agent sees
the world after the coworker has acted.

## How a run ends

The world writes one final snapshot, and the grade reads only that. `POST /data/finalize` in
`environment/server.py` writes it, once. Four things can call it:

- **Sign-off.** The agent calls `sign_off`. The world's entrypoint
  (`harbor/container/world_entrypoint.sh`) sees the sign-off file and calls finalize within about a
  second.
- **The agent loop stops.** It hit its step limit or its timeout, the model failed, or it crashed. The
  reference agent's harness (`harbor/agent.py`) tells the world how the loop ended. It posts that from
  inside the world's container, because the world believes an outage or a crash only from there.
- **Harbor's collect step.** Before Harbor collects the files, it calls finalize for an agent that
  stopped without signing off.
- **The container stops.** The entrypoint calls finalize one last time.

Finalize records how the run ended in `run_end.json`. The world's own facts win: a sign-off, then the
end of the day, then what the runner reported. Finalize then waits for tool calls and coworker turns
still running, and archives `/filesystem` and `/.apps_data` into `final_snapshot.tar.gz`
(`write_final_snapshot` in `environment/boot.py`).

### What VOID means

A VOID run measured nothing about the agent, because the world did not run as the task wrote it.
`grader/health.py` decides this from the snapshot. A run is VOID when, for example:

- an event that came due never fired;
- a coworker's turn was lost;
- a coworker did not say a fixed line the task gave it;
- the model provider kept failing (`outage`), or the harness crashed (`crash`);
- the world recorded a fault of its own;
- an agent other than the scripted gold driver played in a world booted for the gold answer.

A VOID run's grade carries `reward` 0 and `void` 1, and `tests/test.sh` then withdraws that
`reward.json` to `reward.void.json` with a `grading_error.json`, so Harbor records it as missing a reward. See [results](results.md) for
how that affects aggregation. [How a run ends](../src/coworker_bench/agent/README.md#how-a-run-ends)
lists the endings the agent loop reports.

## How grading works

The verifier runs `tests/test.sh`, which calls `harbor/container/grade_to_reward.py`. The grader in
`src/coworker_bench/grader/` then runs these steps:

1. **Read the inputs** (`inputs.py`): the checks, the seed drive and the final snapshot.
2. **Read the run** (`run.py`): every tool call, every message and who received it, the events that
   fired, the sign-off time and the files.
3. **Check run health** (`health.py`): whether the world worked. It also finds the events the
   agent's own sign-off cut off. Those count against the agent, not the world. A second judge pass
   checks each coworker turn against that coworker's rules. A break can add a warning, but it never
   changes the verdict.
4. **Ask the judge** (`judge.py`): the AI judge runs as Claude Code without a screen
   (`claude_code.py`). Its model calls go through LiteLLM (`gateway.py`), so any provider works. It
   reads `judge_instructions.md`, a short summary of the world, the snapshot and the seed drive. It
   answers each check with pass, fail or undecidable, and quotes its evidence.
5. **Score** (`score.py`):
   - each quote is looked up where the judge says it is;
   - an undecided check makes the grade INCOMPLETE;
   - otherwise the grade is PASS when every check passed, and FAIL when any check failed;
   - the score is the share of checks passed;
   - a VOID run health makes the grade VOID.
6. **Write the reward** (`reward_json`):

| verdict | `reward.json` |
|---|---|
| PASS | `reward` is the score (1.0), `pass` is 1 |
| FAIL | `reward` is the score, `pass` is 0 |
| VOID | `reward` 0, `pass` 0, `void` 1, and the score in `partial_score`; `test.sh` withdraws the file to `reward.void.json` so the trial is ungraded |
| INCOMPLETE | no file. Harbor records `RewardFileNotFoundError` and counts the trial as 0 |

`grade.json` beside it holds each check's verdict and the judge's reasons.

## From task file to Harbor task

A task is one folder with one task file, `task.manifest.json`, and the files the world starts with.

1. **Check** (`cb check`, `src/coworker_bench/check/`): finds mistakes in the task before anyone runs
   it.
2. **Compile** (`cb compile`, `src/coworker_bench/compiler/`): turns the task file into a world folder,
   `<task>/build`. It writes the apps to start (`mcp_config.json`), the coworkers, events and clock
   (`coordinator_state/config/config.json`), who may see which folders, the seed data, the agent's
   opening prompt and the gold run.
3. **Package** (`cb package`, `src/coworker_bench/harbor/package.py`): turns the build into a Harbor
   task folder. It puts each part with the container that may read it: the world's files under
   `environment/world/`, the opening prompt in `instruction.md`, the checks under `tests/`, and the
   gold answer under `solution/`.
4. **Run** (`cb run`): calls Harbor on the package. Harbor builds the three containers on the images
   from `cb image build`, runs the agent, collects the snapshot, and runs the verifier.

[examples/README.md](../examples/README.md) walks through this loop on the example task.

## The source tree

Every part imports as `coworker_bench.*` with `src/` on the Python path.

| path | what it is |
|---|---|
| `src/coworker_bench/task/` | the task file's data model, and how a task file is loaded |
| `src/coworker_bench/check/` | finds mistakes in a task before it runs (`cb check`, `cb gold`) |
| `src/coworker_bench/compiler/` | turns a task file into a world folder (`cb compile`) |
| `src/coworker_bench/environment/` | the world: the server, the gateway, the coordinator and its clock |
| `src/coworker_bench/environment/apps/` | the apps the agent works in, each its own small project |
| `src/coworker_bench/agent/` | the agent loop, run for the agent being tested and for every coworker turn |
| `src/coworker_bench/grader/` | grades a final snapshot with the AI judge (`cb grade`) |
| `src/coworker_bench/harbor/` | packages a task for Harbor, builds the images, and the scripts that run in the containers |
| `src/coworker_bench/cli/` | the `cb` command |
| `src/coworker_bench/provider_env.py` | provider keys and gateway settings |
| `src/coworker_bench/environment/utils/coworker_model.py` | simulated coworker model and effort settings |
| `src/coworker_bench/versions.py` | model defaults and version pins |
| `src/coworker_bench/desktop/` | the optional browser desktop |
| `runtimes/` | the locked library sets of the world and of the agent loop |
| `docker/` | the image recipes |
| `examples/` | one small example task, `first-task` |
| `tests/` | the tests, including the freeze checks of what the agent sees |

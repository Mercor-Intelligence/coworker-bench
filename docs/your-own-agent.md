# Run your own agent

Every packaged task is a native [Harbor](https://github.com/harbor-framework/harbor) task. The
reference agent is Coworker Bench's own agent loop, but any Harbor agent that can use an MCP server
can do the task instead. This page says what such an agent gets, what it must do, and how to run it.

## What a package gives an agent

`cb package <task> --out packages/ --compile` writes one folder per task
(`src/coworker_bench/harbor/package.py`). A run starts three containers, each built on its own image:

- the world, on the base image;
- `main`, on the agent image, which is where your agent installs itself and runs. It holds nothing of
  the world or the judge;
- the verifier, on the grader image, which holds the grader and the judge plus only the world files
  the grader imports. It holds none of the world's apps, gateway or coordinator runtime.

| container | holds | the agent can reach it |
|---|---|---|
| `world` | the world: apps, coworkers, the simulated clock | through MCP at `http://world:8080/mcp/` and the world's health and finalization endpoints |
| `main` | the agent | it is the agent's own container |
| the verifier | the grader, the judge, the checks and the starting files | no; it starts after the agent's container is gone |

`task.toml` declares the world as an MCP server:

```toml
[[environment.mcp_servers]]
name = "world"
transport = "streamable-http"
url = "http://world:8080/mcp/"
```

Harbor hands this server to an agent that says it takes MCP servers. In Harbor 0.24 (the version
this repo pins in `src/coworker_bench/versions.py`), that is an agent whose `capabilities` has
`mcp_servers=True`. Harbor 0.23 has no such field.

## What the agent sees

- **The instruction.** Harbor passes `instruction.md` as the task text. It is the whole opening
  prompt.
  - A task normally sets `targetAgent.agentInstructions`, as `examples/first-task` does. The file is
    then those instructions exactly as the task wrote them, with no marker and no note. The reference
    agent plays them as its one user turn. The instructions say who the agent is, its position and
    address, and where its seat folder is.
  - A task can instead set `targetAgent.systemPrompt`, which still works. The file is then the system
    prompt, a `<!-- kick-start -->` marker line, and the generated kick-start brief that provisions the
    agent's seat, followed by a note that `/filesystem/` is the world's. The reference agent splits on
    the marker and plays the two halves as the system and user turns. Any other agent can read the
    file as one instruction.

  The agent learns its actual work from mail, chat and files in the world.
- **The tools.** Connect to the MCP URL without a bearer token; that makes the caller the agent
  being tested. The tools are the apps the task lists in `environment.apps` (`filesystem_server_*`,
  `code_execution_server_*`, `mail_server_*`, `chat_server_*`, `calendar_server_*`,
  `sheets_server_*`) and four that run the day:

  | tool | does |
  |---|---|
  | `get_time` | the simulated time |
  | `wait` | lets simulated time pass; what arrives meanwhile is returned |
  | `await_next` | waits until someone messages the agent |
  | `sign_off` | ends the agent's day |

The world keeps moving on its own clock. Coworkers answer mail and chat, and scheduled events
happen, whether or not the agent is watching.

## Your agent must not

The world believes a call that names someone other than the agent (a coworker or the world itself)
only when the call comes from inside the world's own container
([the trust model](../src/coworker_bench/environment/README.md#trust-model)). A call from the agent's
container is the agent's, whatever it says. Still, your agent and its harness must not:

- set `actor_id` or any key that starts with `cb_` in the MCP `_meta` of a call.
- send a bearer token other than what Harbor gives it. Harbor's server entry in `task.toml` has
  none.

Code the agent runs with the code tool has no network. Each call runs under a filter that makes
`socket()` fail for the internet families, so the code cannot reach the world's port,
`/data/finalize` or anything else. The agent reaches the world only through its MCP tool calls.

## How a run ends

The grader reads the world's final snapshot, `/logs/world/final_snapshot.tar.gz`. The world writes
it, never the agent.

1. **Sign off.** When the agent calls `sign_off`, the world writes the snapshot within about a
   second. This is the normal ending.
2. **Stop without signing off.** Tell the world how you stopped. Then Harbor's collect step (in
   `task.toml`) asks the world for the snapshot (`POST http://world:8080/data/finalize`) and waits
   for the file.

   Your agent posts the ending itself, as JSON: `{"ended": "stopped"}`. The endings are `stopped`,
   `step_cap`, `timeout`, `outage`, `error` and `crash`. The reference agent posts the one its loop
   ended with. When Harbor's own agent timeout (`[agent] timeout_sec`) stops it first, it posts
   `timeout`, or `outage` when the loop's last model call had failed because the provider was down.

   An `outage` (the model provider failed) or a `crash` (the harness failed) voids the run, because
   it measured nothing about the agent. Any other ending is graded. The world takes an `outage` or a
   `crash` only from inside its own container, since a post from the agent's container could be the
   agent asking not to be graded. So the reference agent's harness runs its post in the `world`
   service (Harbor's `service_exec`). Posted from the agent's container, either one is recorded as
   `unreported`.

   An agent that posts nothing leaves only the collect step's own request, which carries no body. The
   world records that end as `unreported`. It is not a crash and does not void the run, so a provider
   outage that stops an agent which never reported it is graded as the agent's failure.

   The world writes the snapshot once. A later request changes nothing, and a request with no body
   never replaces an ending already posted.

Once the world has recorded how the run ended, it is closed. Its clock stays where the agent left
it, and it refuses every call from the agent's seat, reads included. A call that was still running,
such as a `wait`, stops at that point, so nothing comes due after the agent left. Coworker turns
already under way still finish before the snapshot is taken.

The agent's container mounts the world's log folder read-only. It can see the snapshot appear but
cannot write it.

## Run it

Follow the [quickstart](../README.md#quickstart) and [build all four images](../README.md#build-the-images).
Set the provider keys for your agent and the models that run the world and the judge. By default
the simulated coworkers and judge use Fireworks, so set `FIREWORKS_API_KEY`. An installed agent
sets up its own model and keys. The reference agent uses LiteLLM in Harbor's host process:

```bash
cb run packages/accounts-assistant-stolen-cheque-stop --model openai/gpt-5
```

Set `OPENAI_API_KEY` for that example. Harbor's `-m` and `--ak` flags apply only to direct Harbor
commands. For gateway and reference-loop overrides, run from the repo root with:

```bash
uvx --with "$PWD[agent]" harbor@0.24.0 run -p packages/accounts-assistant-stolen-cheque-stop \
  -a coworker_bench.harbor.agent:ReferenceAgent -m openai/gpt-5 -e docker -o ~/harbor-jobs -y \
  --ak api_base=https://gateway.example/v1 --ak custom_llm_provider=openai \
  --ak 'gateway_headers={"X-Run":"example"}'
```

Without an explicit gateway key, LiteLLM reads the provider key from the host environment.
The [loop defaults](../src/coworker_bench/agent/loop_agent/README.md#defaults) list other overrides.

The same reference loop is a Harbor agent, `coworker-bench`
([harbor-framework/harbor#4507](https://github.com/harbor-framework/harbor/pull/4507)). With a Harbor
release that includes it, nothing from this repository is needed on the host:

```bash
harbor run -d mercor/coworker-bench -a coworker-bench -m openai/gpt-5 --ak max_steps=150
```

It is built on Harbor's `cb-loop-harness`, a generic model loop over a task's MCP servers, plus the
Coworker Bench contract: the package's `CB_*` limits, the day-end tool statuses, the run ending
posted to the world, and the coworkers' turns copied into the trajectory. Options are the ones
`harbor agents schema coworker-bench` prints; model keys resolve through Harbor's own agent-auth
resolution, so `--base-url` and `--api-key-name` work as for any Harbor agent.

`cb run` starts Harbor for you. `--agent` names the agent under test. `loop` (the default) is
the reference agent. Any other value goes to Harbor's `-a` as given, so it can be a Harbor built-in
agent's name or the import path of your own class.

A Harbor built-in agent, by name:

```bash
cb package <task_dir> --out packages/ --compile
cb run packages/<slug> --agent <agent-name> --model <provider/model>
```

For a local class, invoke the module directly. The `cb` alias sets its own `PYTHONPATH`, so
prepending a module path to the alias will not work. See [Write an agent class](#write-an-agent-class)
for a concrete example. Add `--dry-run` to see the Harbor command before running it.

Preflight checks the simulated coworker and judge models. It only probes the agent model when
running the reference loop. Custom agents set up and check their own keys and models.

Your agent's container does not hold the world's files. `/filesystem/`, your seat folder included,
is the world's, so an agent with its own shell cannot read it there. It reads it with the world's
filesystem tools (`filesystem_server_*`, which only list, search and read) and changes files through
the world's tools that write them (for example `code_execution_server_*`). A task with
`systemPrompt` adds this reminder to `instruction.md`; one with `agentInstructions` keeps that
text verbatim.

See [results](results.md) for where Harbor puts the score, how to read it, and which artifacts
remain when grading fails.

## Write an agent class

This smoke agent signs off through MCP without calling an agent model. It should produce a scored
trial, not solve the task. Save it as `"$scratch/my_agent.py"`, using the scratch directory from
the [quickstart](../README.md#quickstart):

```python
import shlex

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import BaseInstalledAgent


class MyAgent(BaseInstalledAgent):
    capabilities = AgentCapabilities(mcp_servers=True)

    @staticmethod
    def name() -> str:
        return "mcp-smoke"

    def version(self) -> str:
        return "0.1.0"

    async def install(self, environment):
        pass

    async def run(self, instruction, environment, context):
        url = next(server.url for server in self.mcp_servers if server.name == "world")
        script = """
import asyncio
import sys

from fastmcp import Client

async def main():
    async with Client(sys.argv[1]) as client:
        await client.call_tool("sign_off", {})

asyncio.run(main())
"""
        result = await environment.exec(command=shlex.join(["/app/runtimes/agent/.venv/bin/python", "-c", script, url]))
        if result.return_code != 0:
            raise RuntimeError(result.stderr)
```

With the images built and the default Fireworks key set, run it from the repo root:

```bash
PYTHONPATH="$PWD/src:$scratch" uv run python -m coworker_bench.cli run \
  "$scratch/packages/first-task" --agent my_agent:MyAgent --jobs-dir "$scratch/custom-jobs"
cb results "$scratch/custom-jobs"
```

`main` is the agent image, so it already has Python 3.13, `uv`, `curl` and Node. It also holds the
reference agent's loop, which the oracle's `solve.sh` runs. Write the agent's
trajectory under `/logs/agent/`; `task.toml` collects `/logs/agent/trajectory.json` as an artifact. The reference agent writes its own record as `loop_trajectory.json` and rewrites it as an ATIF `trajectory.json` after the run.

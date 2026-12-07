# agent

The loop that runs in the Harbor process for the target agent (`src/coworker_bench/harbor/agent.py`)
and in a coworker subprocess (the coordinator runs it, see
`src/coworker_bench/environment/coordinator/state/store.py`).

`agent_config.json` names the loop:

- `loop_agent`: a model drives the turns.
- `scripted_agent`: replays `agent_config_values.script` instead of calling a model. Used for gold
  runs, scripted coworkers and `tests/tool_surface/scripted_run.py`.

What sets a run's score and its simulated time lives in `loop_agent/main.py` (turns, nudges, step
and time limits), `utils/llm.py` (request shaping, the retry ladder), `utils/mcp.py` (tool-result
shaping) and `utils/sim_time.py` (the cost each turn reports to the world's clock).

The `agent` extra installs the Harbor process dependencies from the root package. The loop-only runtime
lock remains in `runtimes/agent/`.

```bash
cd runtimes/agent && uv sync
PYTHONPATH=../../src uv run python -m coworker_bench.agent.main --trajectory-id <id> \
  --mcp-gateway-url http://127.0.0.1:8080/mcp/ --initial-messages messages.json \
  --agent-config agent_config.json --orchestrator-model anthropic/claude-opus-5-5 \
  [--mcp-gateway-actor-id <coworker>] [--orchestrator-extra-args extra.json] --output trajectory.json
```

## How a run ends

The loop tells the world how its run ended, and run health reads that account.
`stopped`, `step_cap`, `timeout` and `error` are the agent's own and are graded. `outage` and `crash`
are not the agent's doing, so they void the run. The world accepts `outage` or `crash` only from a request routed through its own container. Harbor's
`ReferenceAgent` posts the report via the world service after the host-side loop ends. If that service exec fails,
it falls back to the agent container, which cannot report a voiding ending.

| account | when |
|---|---|
| `stopped` | the agent finished its day (it signed off, or the loop stopped) |
| `step_cap` | the loop used `max_steps` turns |
| `timeout` | the run's `timeout` passed |
| `outage` | the model provider kept failing: a call failed past its retries, or the run's `timeout` passed while calls were failing |
| `error` | the model itself failed: a full context window, a request its API refuses for what the conversation holds, or one slow response that ended the run outside a turn |
| `crash` | anything else ended the run early |

A failed model call is retried (`utils/llm.py`: up to 10 tries, backing off from 5 s). The compiler
sets `LLM_MAX_RETRIES` in each coworker's subprocess env from that turn's compiled attempt count.
What decides between `timeout` and `outage`
is the last failed call before the time ran out:

- A rate limit, a 5xx answer, or a refused or dropped connection is the provider failing: `outage`.
- LiteLLM reports every timeout as `Timeout`. A timeout while connecting, while waiting for a free
  connection or while sending the request means the provider, or a proxy in front of it, did not take
  the request. That is an `outage`. So are two or more tries in a row that timed out with no answer
  between them, because nothing is answering.
- What is left is one response that took longer than `llm_response_timeout`. The model was still
  working and the provider was up. The time it costs is the agent's own, so a run whose time runs out
  on it ends `timeout`.

Inside a turn, a response timeout still failing after its retries ends that turn, and the loop goes
on to its next one. The count of timeouts in a row carries over to it. A response timeout that ends the run
outside a turn (`_ended_by_error`) is judged by the same rule: `outage` when it is one of the provider
cases above, otherwise `error`, the model's own.

`utils/error.py` (`is_provider_outage`, `timed_out_status`) holds the rule.

## Harbor process

`ReferenceAgent` runs the loop in Harbor's process, where LiteLLM reads provider keys from the host
environment. See [Run your own agent](../../../docs/your-own-agent.md#run-it) for provider keys, reference-agent
options and direct Harbor gateway commands.

## Tracing with Langfuse

Tracing is off by default. It turns on when both `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are
set in the environment of the process that runs the loop. `utils/llm.py` then registers LiteLLM's
`langfuse` callback for every model call that process makes, the agent's and the coworkers' alike.
`LANGFUSE_HOST` picks where traces go. Without it, LiteLLM sends them to Langfuse's cloud
(`https://cloud.langfuse.com`). Each trace holds the whole request and response, the token counts
and the latency, and is tagged with the actor that made the call (`actor:<id>`). LiteLLM reads the
keys itself, and the loop never logs them. The `langfuse` package is in the loop's locked libraries
(`runtimes/agent/pyproject.toml`).

A packaged Harbor run passes no `LANGFUSE_*` variable to any container, so tracing stays off there.
It runs only where you set the keys yourself, for example when you run the loop by hand as above.

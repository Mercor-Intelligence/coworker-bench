# Loop Agent

The standard agent. A model drives the turns, and a turn with tool calls runs them. A turn with no
tool call ends the run, unless `max_text_only_turns` allows more in a row; until then the loop
answers "Continue.". The run also ends when the day ends (the agent signs off, or the day is
complete), after `max_steps` turns, or after `timeout` seconds. When `final_step` is set, the last
allowed turn gets its message and only its tools. There is no context summarization.

## Defaults

This is the one page that lists the defaults. Two sets apply, depending on how the loop agent starts.

- **A packaged run** (`cb run`, or Harbor with `-a agent.loop_agent:LoopAgent`) uses the
  task's limits. `src/coworker_bench/harbor/agent.py` reads them from the agent's container and hands
  them to the loop. A task that sets none gets the values in the first column.
- **The bare loop agent** (`python -m coworker_bench.agent.main`, see
  [the agent README](../README.md)) uses the values in the second column when its `agent_config.json`
  leaves a setting out.

| setting | packaged run | bare loop agent |
|---|---|---|
| `max_steps` | the task's `CB_MAX_STEPS`; 200 if the task sets none | 100 |
| `timeout` (seconds) | the task's `CB_LOOP_TIMEOUT_SEC`; 3600 if the task sets none | 10800 |
| `max_text_only_turns` | 3 | 1 |
| `tool_call_timeout` (seconds) | 600 | 60 |
| `llm_response_timeout` (seconds) | 300 | 600 |

The packaged values come from `src/coworker_bench/versions.py` (`DEFAULT_LOOP_TIMEOUT_SEC`),
`src/coworker_bench/compiler/__init__.py` (the task defaults) and `ReferenceAgentOptions` in
`src/coworker_bench/harbor/agent.py`. The bare values are in `main.py` in this folder. The tool timeout logs a slow call; it does not cancel it. When running Harbor directly,
`--ak max_steps=300` and other agent kwargs override the packaged values.

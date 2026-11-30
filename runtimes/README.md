# runtimes

The world and the agent loop install different sets of dependencies.

| folder | runs | exact versions |
|---|---|---|
| `environment/` | the apps, coordinator and clock | [world lockfile](environment/uv.lock) |
| `agent/` | the agent loop, including simulated coworker turns | [agent lockfile](agent/uv.lock) |

Each folder is a `pyproject.toml` and a `uv.lock`, with no code. The code comes from `src/` on the
Python path. In the image, each becomes its own installed environment:
`/app/runtimes/environment/.venv` runs the world, and `/app/runtimes/agent/.venv` runs the agent
loop.

Everything else (task, compiler, grader, harbor and the command line) uses the library list at the
repo root.

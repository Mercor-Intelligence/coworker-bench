# harbor

Runs tasks as [Harbor](https://github.com/harbor-framework/harbor) tasks.

| file | does |
|---|---|
| `package.py` | turns a compiled task into a Harbor task folder (`cb package`) |
| `templates/` | the files of a Harbor task folder: `task.toml`, the three Dockerfiles, the compose file, the grading and gold scripts |
| `readme.py` | the package's `README.md`: the task's scenario with actor ids replaced by names, one heading per section |
| `agent.py` | the agent Harbor runs (`ReferenceAgent`): a host-side agent that runs the loop in Harbor's process and relays HTTP through the agent container. `cb run` installs it through this checkout's `agent` extra; a plain `harbor run` names it as `coworker_bench.harbor.agent:ReferenceAgent` with this checkout's `agent` extra installed |
| `container/world_entrypoint.sh` | starts the world in its container and saves the snapshot when the agent signs off or the container stops |
| `container/grade_to_reward.py` | grades the snapshot in the grading container and writes Harbor's `reward.json` |
| `images.py`, `build.py` | gather the files for the Harbor base, agent and grader images, and build them (`cb image`) |

A packaged task runs three containers:

- `world`: the environment, one layer over the base image, built from the package's `environment/world/`.
- `main`: the agent's container, run on the agent image. It holds nothing of the world, the grader
  or the judge, and never sees the task's answers. It is the only container on the world's network:
  the reference agent runs on the host and relays its MCP requests through it, the oracle's
  `solve.sh` runs the scripted loop in it, and another Harbor agent installs itself in it.
- the grading container: one layer over the grader image. It holds the grader and the judge, plus
  the world files the grader imports to read a run as the world does: nine coordinator files, the
  tool-name matcher and `world_contract` (`docker/harbor-grader.contents.txt` lists them). None of
  the world's apps, gateway or coordinator runtime is in it. It reads the final snapshot, the
  package's checks file and the judge's brief.

Build the base (world) and agent images from the same commit. A gold world (`CB_WORLD_GOLD=1`) voids
any run whose calls do not carry the scripted harness's `X-Coworker-Bench-Harness` header, so an agent
image older than the world's would void oracle runs.

## What a package holds

```
<task>/
  README.md                   the scenario: crux, summary, justification, principle, right path
  task.toml  instruction.md
  task.manifest.json          the task file, as the catalog holds it; no container receives it
  environment/
    Dockerfile  world.Dockerfile  docker-compose.yaml
    world/
      apps.json               the apps the world starts
      coworkers.json          the coworkers and the clock
      coworkers.oracle.json   the same for an oracle run (CB_WORLD_GOLD=1)
      access.json             which folders each person's file tools reach
      seed/
        files/                the shared drive as the agent first finds it
        mail/ calendar/ chat/ ...   one folder per app
  solution/
    solve.sh
    script.json               the gold leaf's script, the opening prompt and the loop config
  tests/
    Dockerfile  test.sh
    checks.json               the task file without its gold runs and run defaults
    judge_instructions.md     the judge's brief
    seed/files/               the shared drive before the run
```

The world's boot reads the compiler's own layout (`mcp_config.json`, `coordinator_state/`,
`seed_filesystem/`, `seed_appsdata/<app>/`, `chat_seed/`), so `world.Dockerfile` copies each file and
folder of `environment/world/` to that path in the image, one `COPY` line each. `package.py` writes the
lines from the same table (`WORLD_FILES`, `SEED_DIRS`) that lays the folder out, so the two cannot
disagree. The image's `/app/world` is the compiled build, less `orchestrator_config.json`. That file
only stamps the build with its task revision for grade records, and no container of a Harbor run
opens it.

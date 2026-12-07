# Glossary

The words this project uses for its own parts, in the order a run meets them. Each one is a name in
the task file or the code.

## The task and the world

- **Task**: one folder, `task.manifest.json` plus the files the world starts with. It says who works there, what happens, and what is graded.
- **World**: the simulated workplace one run happens in, with its apps, coworkers and clock.
- **Seat**: the position the agent takes over, with its mailbox, chat channels and the `seat/` folder of files it reads first.
- **Actor**: a person named in the task file; an actor with a `vca` is played by a model, and one without is named but never plays.
- **Coworker**: an actor the world plays, so anyone in the world other than the agent being tested.
- **Simulated coworker**: an actor played by a model, configured in that actor's `vca` block.
- **Target agent (TA)**: the agent being tested and graded; its id in the task file is `target_agent`.
- **Reference agent**: Coworker Bench's own agent loop (`src/coworker_bench/agent/`), which `cb run` puts in the target agent's seat unless `--agent` names another Harbor agent; see [your-own-agent.md](your-own-agent.md).
- **Adaptive**: a coworker run by a model, which wakes when something reaches it or one of its moves is due, and decides what to do.
- **Scripted**: a coworker or agent that replays recorded turns instead of calling a model, as in a gold run.
- **Move**: one thing a coworker does on its own at a set time or after the agent acts, either fixed words (`say`) or a `directive` the model carries out in its own words.
- **Beat**: a scheduled moment in the simulated day when the coordinator makes something happen, such as an event or a coworker's move coming due.

## Gold runs

- **Leaf**: one recorded run in the task's `goldExecution`, with the target agent's calls, any scripted coworkers and the verdict it must get.
- **Gold**: the leaf that does the task the intended way and must pass with no failed check; `cb gold` replays it and `run --oracle` plays it.
- **Fork**: a leaf that takes one deliberate wrong path and must fail the checks it names, or be voided.

## Building and checking

- **Build**: the world folder `<task>/build` that `compile` writes and the environment boots from.
- **Revision**: which version of a task a build was compiled from, a hash of the task file and the seeded world that is stamped into the build, so a grade says what it scored.
- **Freeze**: the tool-surface checks in `tests/tool_surface/`, which record every tool's name, description, schemas and error text in `golden/` and fail when what the agent sees changes.

# compiler

Turns a task file into a world folder (`build/`), which is everything the environment needs to boot.

| file | writes |
|---|---|
| `__init__.py` | `compile_task`: runs every step below into `build/` |
| `apps.py` | `mcp_config.json`: which apps the task uses and how to start each |
| `coordinator.py` | `coordinator_state/config/config.json`: the coworkers, scheduled events and the clock |
| `trigger_lint.py` | nothing: fails the compile when an event or trigger can never work, such as a tool no app serves (also part of `cb check`) |
| `prompt.py`, `seat.py` | `initial_messages.json`: the task's `targetAgent.agentInstructions` as one user turn, or its `systemPrompt` and the generated kick-start |
| `assets.py` | `seed_filesystem/`: the files the agent's drive starts with |
| `chat.py`, `chat_seed.py` | the chat history the world starts with |
| `mail_seed.py`, `mail_directory.py` | the mailboxes and the list of addresses that exist |
| `fs_tenancy.py` | which folders each person can see |
| `authority.py`, `deliverables.py` | the handbook's who-decides-what section, and (optionally) the deliverables list |
| `vca_prompts.py` | each coworker's full system prompt, slots filled, written out for people to read |
| `gold_execution.py`, `gold_leaves.py` | the gold run: the task's correct answer as scripts, and the world they play in |

```bash
cb compile path/to/task
```

The world reads `config.json` strictly. A key it does not know fails the boot. Recompile a world after
upgrading. A build also keeps the agent's run settings it was compiled with: its model, step limit and
loop timeout (3600 s unless the task's `runDefaults.limits.timeout` sets one). `cb package`
copies them from the build, so recompile, then package again, to pick up new defaults.

# Shared app packages

Code several apps share, each a small Python project the apps install by path.

| package | used by | for |
|---|---|---|
| `app_kit` | every app | How a tool answers (the result envelope), who is calling (the coordinator's stamp), what an argument may hold, and one call at a time with files saved whole |
| `world_contract` | every app that uses the kit, and the world, the grader and `check` | The result envelope, the one rule for whether a call took effect, which apps get the caller stamp, and how a mailbox, an Office file and the world's clock file are read. Standard library only |
| `mcp_schema` | every app | Flattens tool input schemas into the form every model provider accepts (`FlattenInputSchemas`, `FlatBaseModel`, `OutputBaseModel`, `flatten_schema`) |
| `mcp_actor` | filesystem, mail, spreadsheets | Works out who is calling an app, and the paths each caller may use |
| `mcp_tenancy` | filesystem, mail, spreadsheets | Decides which folders each person can see |

An app installs a package from here instead of copying its code. The two copies that remain, both
in the mail app, are kept equal by `tests/test_copies_stay_equal.py`.

Every app installs `mcp_schema` from here and pins the same fastmcp version
(`tests/test_one_schema.py` checks both), because both decide the tool schemas the agent sees.

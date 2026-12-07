# mcp_tenancy

Decides where each actor's paths lead on the shared filesystem, through a mount table per actor.
`mcp_actor.paths` alone has only two tenancies: the target agent and the coordinator use
`/filesystem`, and any other actor uses `agent_filesystems/<id>`.

Each actor gets an ordered list of mounts `(virtual_prefix → physical_root, mode)`. A tool call's
virtual path is resolved by longest-prefix match. Then it gets the same containment and symlink check
that `mcp_actor` enforces, per mount, with each mount its own sandbox root. Redaction goes through
every mount, so no physical layout is shown back to an agent.

**The mount table is required.** `ACTOR_FS_TENANCY` must name the table's JSON file. If it is unset,
unreadable or malformed, resolving a path raises `TenancyConfigError`, and each app calls
`require_table()` at startup so a world without a table fails to boot.

**Opening a resolved path.** `resolve_virtual_path` checks a path when it is resolved, but the
agent's code can swap a file or folder on it for a symlink before the app opens it. An app opens or
changes a resolved path with `open_in_root`, `read_bytes_in_root`, `write_bytes_in_root`,
`stat_in_root`, `makedirs_in_root` or `unlink_in_root`. They resolve the path once, check it against
its mount's root, then walk from that root one folder at a time without following a symlink, and
raise `ActorPathError` for a symlink that leads out of the root. A symlink that stays inside the root
still works.

**One copy, installed by path.** This folder is the only copy. Each app that needs it lists
`mcp-tenancy` as a dependency and installs it from `apps/_shared/mcp_tenancy` (see
`apps/_shared/README.md` for which apps, and for the apps that use its copy of `mcp_actor.paths`).

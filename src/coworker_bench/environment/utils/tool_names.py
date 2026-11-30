"""Match configured tool names against the names FastMCP serves.

One proxied server serves `{tool_name}`; several serve `{server_name}_{tool_name}`.
"""


def tool_name_matches(configured_tool_name: str | None, observed_tool_name: str) -> bool:
    """Match a configured name against an observed one: "mark_read" matches "email_mark_read", not the reverse."""
    if configured_tool_name is None:
        return True
    return configured_tool_name == observed_tool_name or observed_tool_name.endswith(f"_{configured_tool_name}")


def tool_counts_by_server(observed_tool_names: list[str], expected_servers: list[str]) -> dict[str, int]:
    servers_with_tools: dict[str, int] = {}
    single_server = len(expected_servers) == 1
    if single_server:
        server = expected_servers[0]
        if observed_tool_names:
            servers_with_tools[server] = len(observed_tool_names)
    else:
        # Longest name first, so "api_v2_tool" is not claimed by "api".
        sorted_servers = sorted(expected_servers, key=len, reverse=True)
        claimed_tools: set[str] = set()

        for server in sorted_servers:
            prefix = f"{server}_"
            matching = [name for name in observed_tool_names if name.startswith(prefix) and name not in claimed_tools]
            if matching:
                servers_with_tools[server] = len(matching)
                claimed_tools.update(matching)

    return servers_with_tools

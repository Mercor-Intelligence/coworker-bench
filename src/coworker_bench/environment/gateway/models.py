"""The world's app list (mcp_config.json) and the readiness report."""

from pydantic import BaseModel, Field


class MCPServerConfig(BaseModel):
    """One app: compile declares a stdio command; services.py runs it as an HTTP service."""

    transport: str
    url: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    cwd: str | None = None


class MCPSchema(BaseModel):
    """{"mcpServers": {name: config}}. The name prefixes every tool the app serves
    (`mail_server` -> `mail_server_send_mail`), so it is part of what the agent sees."""

    mcpServers: dict[str, MCPServerConfig] = Field(...)


class ServerReadinessDetails(BaseModel):
    error: str
    attempts: int

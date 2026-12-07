"""What the booted world is serving: its app list and the gateway's lifespan."""

from asgi_lifespan import LifespanManager

from .models import MCPSchema

_mcp_config: MCPSchema | None = None
_mcp_lifespan_manager: LifespanManager | None = None


def get_mcp_config() -> MCPSchema | None:
    """The app list as compiled (stdio commands and env), not as promoted to services."""
    return _mcp_config


def set_mcp_config(config: MCPSchema) -> None:
    global _mcp_config
    _mcp_config = config


def get_mcp_lifespan_manager() -> LifespanManager | None:
    return _mcp_lifespan_manager


def set_mcp_lifespan_manager(manager: LifespanManager) -> None:
    global _mcp_lifespan_manager
    _mcp_lifespan_manager = manager

"""Whether a request to the world's port came from inside the world's own container.

The world serves on every interface because the agent's container must reach `/mcp`, but some
statements and reads are trusted from a loopback peer only (the world's own callers all dial 127.0.0.1).
This holds while the world has its own network namespace, as in the compose file the packager writes
(`harbor/templates/docker-compose.yaml`).
"""

from __future__ import annotations

import ipaddress
from typing import Any


def is_loopback(host: str | None) -> bool:
    """Is `host` a loopback address?"""
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


def peer_host(request: Any) -> str | None:
    """The peer address of a Starlette request, or of anything with `.client` or an ASGI scope."""
    client = getattr(request, "client", None)
    host = getattr(client, "host", None)
    if host is None:
        scope_client = (getattr(request, "scope", None) or {}).get("client")
        if isinstance(scope_client, (tuple, list)) and scope_client:
            host = scope_client[0]
    return host if isinstance(host, str) else None


def from_loopback(request: Any) -> bool:
    """Did `request` come from inside the world's container?"""
    return is_loopback(peer_host(request))

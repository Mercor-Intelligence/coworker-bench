"""Only a caller inside the world's container may speak for someone other than the agent."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fastmcp")

import httpx
from asgi_lifespan import LifespanManager
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.middleware import Middleware

from coworker_bench.environment import boot, server
from coworker_bench.environment.coordinator import (
    middleware,
    runtime,
)
from coworker_bench.environment.utils.peer import is_loopback

OUTSIDE = "172.18.0.3"  # the agent's container, on the compose network
INSIDE = "127.0.0.1"


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.lstat().st_mode)


def test_boot_seal_strips_group_and_other_bits_from_app_data(tmp_path, monkeypatch):
    data = tmp_path / ".apps_data"
    (data / ".coordinator" / "config").mkdir(parents=True)
    (data / "mail").mkdir()
    for f, mode in ((data / ".coordinator" / "config" / "config.json", 0o644), (data / "mail" / "mbox", 0o664)):
        f.write_text("x")
        f.chmod(mode)
    for d in (data, data / ".coordinator", data / "mail"):
        d.chmod(0o755)
    monkeypatch.setattr(boot, "APPS_DATA", data)
    boot._seal_grading_state()
    for p in (data, *data.rglob("*")):
        assert _mode(p) & 0o077 == 0, (p, oct(_mode(p)))


def test_boot_seals_after_the_setup_hook_and_before_ready():
    """container_setup.sh runs as root and may create files; the seal must come after it and
    before the world reports ready (the agent waits for ready)."""
    src = inspect.getsource(boot.boot)
    hook, seal, ready = (
        src.index('run_hook("container_setup"'),
        src.index("_seal_grading_state()"),
        src.index("_ready = True"),
    )
    assert hook < seal < ready


def test_the_partial_snapshot_is_root_only_from_its_first_byte(tmp_path, monkeypatch):
    monkeypatch.setattr(boot, "SNAPSHOT_ROOTS", ())
    old = os.umask(0o022)
    try:
        part = tmp_path / "final_snapshot.tar.part"
        boot._write_archive(part)
    finally:
        os.umask(old)
    assert _mode(part) == 0o600


class _Req:
    def __init__(self, headers=(), client=(OUTSIDE, 40000)):
        self.scope = {"headers": list(headers), "client": client}
        self.client = SimpleNamespace(host=client[0], port=client[1])


def _ctx(meta=None):
    return SimpleNamespace(fastmcp_context=None, message=SimpleNamespace(meta=meta or {}))


@pytest.mark.parametrize(
    "host, inside",
    [
        ("127.0.0.1", True),
        ("127.8.9.1", True),
        ("::1", True),
        ("::ffff:127.0.0.1", True),
        ("172.18.0.3", False),
        ("10.0.0.2", False),
        ("::ffff:172.18.0.3", False),
        ("testclient", False),
        ("", False),
        (None, False),
    ],
)
def test_loopback_is_inside_and_every_other_address_is_not(host, inside):
    assert is_loopback(host) is inside


def test_a_call_with_no_identity_is_the_agent(monkeypatch):
    monkeypatch.setattr(middleware, "get_http_request", lambda: _Req())
    assert middleware._get_actor_id_from_context(_ctx()) == "target_agent"


def test_an_unknown_bearer_is_not_believed(monkeypatch):
    monkeypatch.setattr(
        middleware, "get_http_request", lambda: _Req([(b"authorization", b"Bearer nobody-in-this-world")])
    )
    assert middleware._get_known_bearer_actor_id() is None
    assert middleware._get_actor_id_from_context(_ctx()) == "target_agent"


def test_a_meta_actor_id_from_another_container_is_not_believed(monkeypatch):
    monkeypatch.setattr(middleware, "get_http_request", lambda: _Req())
    assert middleware._get_actor_id_from_context(_ctx({"actor_id": "priya_vca"})) == "target_agent"


def test_a_coordinator_bearer_from_another_container_is_not_believed(monkeypatch):
    monkeypatch.setattr(middleware, "get_http_request", lambda: _Req([(b"authorization", b"Bearer coordinator__x")]))
    assert middleware._get_actor_id_from_context(_ctx()) == "target_agent"


def test_the_worlds_own_markers_from_another_container_read_as_absent(monkeypatch):
    """`cb_verb_dispatch` would let a call skip the after-the-day refusal; `cb_event_id` would claim
    a scheduled event. Neither is the agent's to set."""
    monkeypatch.setattr(middleware, "get_http_request", lambda: _Req())
    context = _ctx({"cb_verb_dispatch": True, "cb_event_id": "e1"})
    assert middleware._is_verb_dispatch(context) is False
    assert middleware._meta_value(context, middleware.EVENT_ID_KEY) is None


def test_a_meta_actor_id_from_loopback_is_believed(monkeypatch):
    monkeypatch.setattr(middleware, "get_http_request", lambda: _Req(client=(INSIDE, 40000)))
    assert middleware._get_actor_id_from_context(_ctx({"actor_id": "priya_vca"})) == "priya_vca"


def test_a_coordinator_bearer_from_loopback_is_believed(monkeypatch):
    monkeypatch.setattr(
        middleware,
        "get_http_request",
        lambda: _Req([(b"authorization", b"Bearer coordinator__x")], client=(INSIDE, 40000)),
    )
    assert middleware._get_actor_id_from_context(_ctx()) == "coordinator__x"


def _resolved_actors(peer: str) -> list[tuple[str, str]]:
    """Serve a gateway-shaped server over streamable HTTP to a client at `peer`. Its `relay` tool
    calls the server back through an in-memory client, as the coordinator does for an event or a
    coworker's verb, while the HTTP call that led to it is still open. Returns (tool, actor) per call,
    as `_get_actor_id_from_context` resolved it."""
    probe = FastMCP("probe")
    seen: list[tuple[str, str]] = []

    class _Who(Middleware):
        async def on_call_tool(self, context, call_next):
            seen.append((context.message.name, middleware._get_actor_id_from_context(context)))
            return await call_next(context)

    probe.add_middleware(_Who())

    @probe.tool
    async def who() -> str:
        return "ok"

    @probe.tool
    async def relay() -> str:
        async with Client(probe) as inner:
            await inner.call_tool("who", {}, meta={"actor_id": "priya_vca"})
        return "ok"

    async def go():
        app = probe.http_app(path="/mcp")
        async with LifespanManager(app):

            def factory(**kwargs):
                kwargs.pop("transport", None)
                return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(peer, 40000)), **kwargs)

            transport = StreamableHttpTransport("http://world:8080/mcp", httpx_client_factory=factory)
            async with Client(transport) as client:
                await client.call_tool("who", {}, meta={"actor_id": "priya_vca"})
                await client.call_tool("relay", {})

    asyncio.run(go())
    return seen


def test_over_http_a_call_from_another_container_is_the_agent_whatever_it_says():
    assert _resolved_actors(OUTSIDE)[0] == ("who", "target_agent")


def test_over_http_a_coworkers_call_from_loopback_keeps_its_name():
    assert _resolved_actors(INSIDE)[0] == ("who", "priya_vca")


@pytest.mark.parametrize("peer", [OUTSIDE, INSIDE])
def test_the_worlds_in_memory_call_keeps_its_name_while_the_agents_call_is_open(peer):
    """The coordinator's own call has no HTTP request. FastMCP's `get_http_request` would hand back
    the agent's, from another container; the world must not read the coordinator's call as that."""
    assert _resolved_actors(peer)[1:] == [("relay", "target_agent"), ("who", "priya_vca")]


def test_finalize_asks_the_caller_who_it_is_before_taking_an_outage():
    params = inspect.signature(server.finalize).parameters
    assert set(params) - {"request"}, "finalize takes no credential or peer check"


@pytest.mark.parametrize(
    "ended, inside, recorded",
    [
        ("outage", False, "unreported"),
        ("crash", False, "unreported"),
        ("outage", True, "outage"),
        ("crash", True, "crash"),
        ("stopped", False, "stopped"),
        ("timeout", False, "timeout"),
        ("error", False, "error"),
        ("step_cap", False, "step_cap"),
        ("unreported", False, "unreported"),
    ],
)
def test_only_a_caller_inside_may_report_an_ending_that_voids_the_run(ended, inside, recorded):
    assert server.accepted_end(ended, inside_world=inside) == recorded


@pytest.mark.parametrize("ended", ["outage", "crash"])
def test_a_gold_world_takes_a_voiding_end_from_the_oracles_container(ended):
    """Harbor's oracle reports from the agent's container (solve.sh --report-end). A gold world takes
    that, so a gold script that dies on a failed call voids the run; any other agent's run in a gold
    world is VOID anyway."""
    assert server.accepted_end(ended, inside_world=False, gold=True) == ended
    assert server.accepted_end(ended, inside_world=False, gold=False) == "unreported"


def _finalize_over_http(tmp_path, monkeypatch, peer: str, body: dict | None) -> str:
    """POST /data/finalize from `peer`; return the reason the run end records."""
    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setenv("CB_WORLD_LOGS", str(logs))
    monkeypatch.setattr(boot, "_ready", True)
    monkeypatch.setattr(boot, "_write_archive", lambda part: part.write_bytes(b"snapshot"))
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    coordinator.store.clock.configure("virtual", "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00")
    monkeypatch.setattr(boot, "get_coordinator", lambda: coordinator)

    async def go():
        # httpx's ASGI transport sends no lifespan events, so the world does not boot under it.
        transport = httpx.ASGITransport(app=server.app, client=(peer, 40000))
        async with httpx.AsyncClient(transport=transport, base_url="http://world:8080") as client:
            answer = (
                await client.post("/data/finalize", json=body)
                if body is not None
                else await client.post("/data/finalize")
            )
            answer.raise_for_status()

    asyncio.run(go())
    return json.loads((tmp_path / "coordinator" / "run_end.json").read_text())["reason"]


@pytest.mark.parametrize("ended", ["outage", "crash"])
def test_an_outage_posted_from_the_agents_container_does_not_void_the_run(tmp_path, monkeypatch, ended):
    assert _finalize_over_http(tmp_path, monkeypatch, OUTSIDE, {"ended": ended}) == "unreported"


@pytest.mark.parametrize("ended", ["outage", "crash"])
def test_an_outage_posted_from_inside_the_world_still_voids_the_run(tmp_path, monkeypatch, ended):
    assert _finalize_over_http(tmp_path, monkeypatch, INSIDE, {"ended": ended}) == ended


@pytest.mark.parametrize("ended", ["outage", "crash"])
def test_the_oracles_outage_from_its_container_voids_a_gold_run(tmp_path, monkeypatch, ended):
    monkeypatch.setenv("CB_WORLD_GOLD", "1")
    assert _finalize_over_http(tmp_path, monkeypatch, OUTSIDE, {"ended": ended}) == ended


def test_a_graded_ending_from_the_agents_container_still_stands(tmp_path, monkeypatch):
    assert _finalize_over_http(tmp_path, monkeypatch, OUTSIDE, {"ended": "timeout"}) == "timeout"


def test_the_collect_steps_bare_finalize_is_unreported(tmp_path, monkeypatch):
    assert _finalize_over_http(tmp_path, monkeypatch, OUTSIDE, None) == "unreported"

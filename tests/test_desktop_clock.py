"""The clock's HTTP controls exist only in a world started for the desktop, and answer only a caller inside the
world's container.
"""

from __future__ import annotations

import pytest

pytest.importorskip("fastmcp")

from fastapi import HTTPException

from coworker_bench.environment import desktop_clock


class _Request:
    def __init__(self, host: str):
        self.client = type("Client", (), {"host": host})()


def test_a_caller_outside_the_world_is_refused():
    with pytest.raises(HTTPException) as refused:
        desktop_clock._inside_world(_Request("172.18.0.3"))
    assert refused.value.status_code == 403
    desktop_clock._inside_world(_Request("127.0.0.1"))


def test_the_controls_are_for_a_desktop_world_only(monkeypatch):
    monkeypatch.delenv(desktop_clock.DESKTOP_WORLD_ENV, raising=False)
    assert not desktop_clock.desktop_world()
    monkeypatch.setenv(desktop_clock.DESKTOP_WORLD_ENV, "1")
    assert desktop_clock.desktop_world()

"""The clock's HTTP controls for a person playing a task at the desktop (`cb desktop`).

GET reads the clock; POST /advance moves it and settles every event and coworker turn that comes due,
as `wait` does. The routes exist only when CB_WORLD_DESKTOP is set and answer only a caller inside
the world's container (`utils/peer.py`), so no agent can move its own clock.
"""

from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, NonNegativeFloat

from .coordinator.runtime import get_coordinator
from .utils.peer import from_loopback, peer_host

DESKTOP_WORLD_ENV = "CB_WORLD_DESKTOP"

router = APIRouter()


def desktop_world() -> bool:
    """Whether this world was started for a person at the desktop (CB_WORLD_DESKTOP)."""
    return os.environ.get(DESKTOP_WORLD_ENV, "").strip().lower() in ("1", "true", "yes")


class AdvanceRequest(BaseModel):
    seconds: NonNegativeFloat


def _inside_world(request: Request) -> None:
    if not from_loopback(request):
        raise HTTPException(
            status_code=403, detail=f"the clock is moved only from inside the world, not from {peer_host(request)!r}"
        )


def _clock() -> dict[str, str | None]:
    clock = get_coordinator().store.clock
    state = clock.read()
    return {
        "mode": state.mode,
        "virtual_now": state.virtual_now,
        "end_time": state.end_time,
        "time_zone": state.time_zone,
        "now": clock.now().isoformat(),
    }


@router.get("")
async def read_clock(request: Request) -> dict[str, str | None]:
    _inside_world(request)
    return _clock()


@router.post("/advance")
async def advance_clock(request: Request, body: AdvanceRequest) -> dict[str, str | None]:
    """Move a virtual clock forward and settle what comes due. 409 on a real clock, which only time moves."""
    _inside_world(request)
    try:
        await get_coordinator().advance_time(body.seconds)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return _clock()

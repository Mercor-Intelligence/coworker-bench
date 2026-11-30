"""The world's process: boots the world from CB_WORLD_DIR, serves the gateway at /mcp, and writes the final snapshot.

    CB_WORLD_DIR=/app/world CB_WORLD_LOGS=/app/world-logs uvicorn coworker_bench.environment.server:app --port 8080

Routes: /mcp (every app, behind the coordinator), /health (200 once booted), POST /data/finalize,
GET /data/coworkers (loopback-only, after the final snapshot), and /coordinator/clock when
CB_WORLD_DESKTOP is set (`desktop_clock.py`).

Only a caller inside this container is believed about who a call is from, that a run ended in an
outage or crash, or may read the coworkers' turns. See "Trust model" in this folder's README.md.
"""

import asyncio
import contextlib
import os
import signal
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from loguru import logger
from pydantic import BaseModel

from . import boot, desktop_clock
from .coordinator.coworker_record import build_coworker_record
from .coordinator.runtime import AgentEnd, get_coordinator
from .gateway.services import get_supervisor
from .gateway.state import get_mcp_lifespan_manager
from .utils.logging import setup_logger, teardown_logger
from .utils.peer import from_loopback, peer_host


async def _boot(app: FastAPI, world_dir: Path) -> None:
    """Boot once the server is listening (the coordinator checks the gateway over HTTP). A failed boot stops the process."""
    try:
        await boot.boot(app, world_dir)
    except Exception as e:  # noqa: BLE001
        logger.exception(f"World boot failed: {e!r}")
        boot.note_boot_failure(e)
        os.kill(os.getpid(), signal.SIGTERM)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logger()
    world_dir = os.environ.get(boot.WORLD_DIR_ENV)
    if not world_dir:
        raise RuntimeError(f"{boot.WORLD_DIR_ENV} is not set; there is no world to boot")
    boot.clear_previous_attempt()
    boot_task = asyncio.create_task(_boot(app, Path(world_dir)))
    yield
    boot_task.cancel()
    # A cancelled boot, its container_setup.sh hook included, must stop before teardown starts.
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await boot_task
    await get_coordinator().stop()
    await get_supervisor().stop()
    if (mcp_lifespan := get_mcp_lifespan_manager()) is not None:
        try:
            _ = await mcp_lifespan.__aexit__(None, None, None)
        except Exception as e:  # noqa: BLE001
            logger.error(f"Error closing the MCP gateway: {e}")
    await teardown_logger()


app = FastAPI(title="Coworker Bench world", lifespan=lifespan)
if desktop_clock.desktop_world():
    app.include_router(desktop_clock.router, prefix="/coordinator/clock")


@app.get("/health")
async def health() -> PlainTextResponse:
    if died := get_supervisor().died():
        return PlainTextResponse(f"app stopped: {', '.join(sorted(died))}", status_code=503)
    if boot.is_ready():
        return PlainTextResponse("OK", status_code=200)
    return PlainTextResponse("booting", status_code=503)


class FinalizeRequest(BaseModel):
    """How the agent's run ended, as the runner saw it."""

    ended: AgentEnd = "unreported"


# Endings that void the run. Only a caller inside this container may report one: the agent's own
# container could be the agent, which would rather be voided than graded. A gold world is the exception,
# because Harbor's oracle can only report from the agent's container.
VOIDING_ENDS: frozenset[str] = frozenset({"outage", "crash"})


def accepted_end(ended: AgentEnd, *, inside_world: bool, gold: bool = False) -> AgentEnd:
    """A voiding `ended` from outside the world's container is recorded as `unreported`, except in a gold world."""
    if ended in VOIDING_ENDS and not inside_world and not gold:
        return "unreported"
    return ended


@app.post("/data/finalize")
async def finalize(request: Request, report: FinalizeRequest | None = None):
    """Write the final snapshot, once. Open to every caller, since calling early only freezes the graded state, as an early sign_off does."""
    if not boot.is_ready():
        raise HTTPException(status_code=503, detail="the world is still booting; there is nothing to snapshot")
    stated = (report or FinalizeRequest()).ended
    ended = accepted_end(stated, inside_world=from_loopback(request), gold=boot.gold_world())
    if ended != stated:
        logger.warning(
            f"/data/finalize: {stated!r} from {peer_host(request)!r}, outside the world's "
            f"container, is recorded as {ended!r}"
        )
    try:
        return await boot.write_final_snapshot(ended=ended)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@app.get("/data/coworkers")
async def coworkers(request: Request) -> JSONResponse:
    """The coworkers' turns, loopback-only: read mid-day they would tell the agent what its coworkers are about to do.

    409 until the final snapshot is written, because the run end is recorded before in-flight turns finish."""
    if not boot.is_ready():
        raise HTTPException(status_code=503, detail="the world is still booting; there are no coworker turns")
    if not from_loopback(request):
        raise HTTPException(status_code=403, detail="coworker turns are read only from inside the world's container")
    if not boot.final_snapshot_written():
        raise HTTPException(
            status_code=409,
            detail="the final snapshot is not written yet; coworker turns are read once the world has quiesced",
            headers={"Retry-After": "5"},
        )
    return JSONResponse(build_coworker_record(get_coordinator().store))

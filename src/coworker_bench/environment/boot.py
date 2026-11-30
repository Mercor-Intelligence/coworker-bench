"""Boot the world from its directory (CB_WORLD_DIR, the compiled task), and write the snapshot the verifier grades.

Boot order matters: apps index what exists when they start, and container_setup.sh sees what the apps
wrote. Seed the files, start the apps behind the gateway, start the coordinator, run container_setup.sh,
then seal app data.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import os
import shutil
import signal
import tarfile
import tempfile
from pathlib import Path

from fastapi import FastAPI
from loguru import logger

from coworker_bench.environment.coordinator import lifecycle
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.runtime import AgentEnd, get_coordinator
from coworker_bench.environment.gateway.gateway import mount_gateway
from coworker_bench.environment.gateway.models import MCPSchema
from coworker_bench.environment.gateway.services import get_supervisor
from coworker_bench.environment.gateway.state import set_mcp_config
from coworker_bench.environment.utils.coworker_model import vca_effort, vca_model_override

WORLD_DIR_ENV = "CB_WORLD_DIR"
WORLD_LOGS_ENV = "CB_WORLD_LOGS"
FINAL_SNAPSHOT_NAME = "final_snapshot.tar.gz"
PARTIAL_SNAPSHOT_NAME = "final_snapshot.tar.part"
READY_MARKER = ".ready"
# The one log on the shared volume, so it must not carry the world's content: the agent's container can read it.
BOOT_LOG_NAME = "boot.log"
# The gold suite's world: coworkers scripted, clock zeroed, for oracle runs only. The grader voids a
# run in which any agent but the scripted one played.
GOLD_WORLD_ENV = "CB_WORLD_GOLD"

FILESYSTEM = Path("/filesystem")
APPS_DATA = Path("/.apps_data")
SNAPSHOT_ROOTS = ("filesystem", ".apps_data")  # archive prefixes; the grader reads these paths
CONTAINER_SETUP = APPS_DATA / "_setup" / "container_setup.sh"
HOOK_TIMEOUT_SECONDS = float(os.environ.get("LIFECYCLE_HOOK_TIMEOUT_SECONDS", "1500"))
# One whole coworker turn plus its kill grace (lifecycle.py has the arithmetic). Harbor's collect hook in
# task.toml must wait longer than this plus the archive time.
QUIESCE_TIMEOUT_SECONDS = float(lifecycle.QUIESCE_TIMEOUT_SECONDS)
_ARCHIVE_SPOOL_BYTES = 16 * 1024 * 1024
_HOOK_POLL_SECONDS = 0.1
_HOOK_STOP_WAIT_SECONDS = 10
_HOOK_DRAIN_GRACE_SECONDS = 5.0

_ready = False
_finalize_lock = asyncio.Lock()


def is_ready() -> bool:
    return _ready


def clear_previous_attempt() -> None:
    """Remove the snapshot and ready marker an earlier attempt left, or a retry would be graded on the first attempt's snapshot."""
    if logs := os.environ.get(WORLD_LOGS_ENV):
        for name in (FINAL_SNAPSHOT_NAME, PARTIAL_SNAPSHOT_NAME, READY_MARKER):
            (Path(logs) / name).unlink(missing_ok=True)


def note_boot_failure(error: BaseException) -> None:
    """Say why boot failed in the shared boot log; the world's own log goes away with its container."""
    if logs := os.environ.get(WORLD_LOGS_ENV):
        with contextlib.suppress(OSError), open(Path(logs) / BOOT_LOG_NAME, "a") as log:
            log.write(f"[world] boot failed: {error!r}\n")


async def boot(app: FastAPI, world: Path) -> None:
    global _ready
    logger.info(f"Booting world from {world}")
    # Off the event loop so /health keeps answering (503) while a large seed lands.
    coordinator_state = await asyncio.to_thread(_seed, world)

    apps = MCPSchema.model_validate(json.loads((world / "mcp_config.json").read_text()))
    set_mcp_config(apps)
    mcp_proxy = await mount_gateway(await get_supervisor().promote(apps, on_died=_app_died), app)
    config_path = coordinator_state / "config" / "config.json"
    config = (
        CoordinatorConfig.model_validate_json(config_path.read_text())
        if config_path.exists()
        else CoordinatorConfig(enabled=False)
    )
    await get_coordinator().start(mcp_proxy=mcp_proxy, config=config)
    if gold_world():
        get_coordinator().mark_gold_world()

    if (world / "container_setup.sh").exists():
        CONTAINER_SETUP.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(world / "container_setup.sh", CONTAINER_SETUP)
        await run_hook("container_setup", f"bash {CONTAINER_SETUP}")
    _seal_grading_state()

    _ready = True
    if logs := os.environ.get(WORLD_LOGS_ENV):
        Path(logs).mkdir(parents=True, exist_ok=True)
        (Path(logs) / READY_MARKER).touch()
    logger.info("World ready")


def _app_died(name: str, code: int) -> None:
    """An app stopped mid-run: a world fault, not the agent's, which the run end carries to the grader."""
    get_coordinator().record_world_fault(f"app {name} stopped (exit code {code})")


def _seed(world: Path) -> Path:
    """Lay the world's files down; return the coordinator_state tree that was seeded.

    An earlier boot's leftovers go first, or a retried trial would start already signed off.
    """
    _clear(FILESYSTEM)
    _clear(APPS_DATA)
    coordinator_state = _coordinator_state(world, Path(tempfile.mkdtemp(prefix="coworker-bench-world-")))
    _unpack(world / "seed_filesystem", FILESYSTEM)
    _unpack(coordinator_state, APPS_DATA, prefix=".coordinator")
    _unpack(world / "seed_appsdata", APPS_DATA)
    _unpack(world / "chat_seed", APPS_DATA, prefix="chat")
    return coordinator_state


def _clear(root: Path) -> None:
    """Remove everything under `root` but keep `root` itself, which may be a mount point."""
    if not root.is_dir():
        return
    for child in root.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def gold_world() -> bool:
    """Whether this run boots the gold suite's world (CB_WORLD_GOLD)."""
    return os.environ.get(GOLD_WORLD_ENV, "").strip().lower() in ("1", "true", "yes")


def _coordinator_state(world: Path, scratch: Path) -> Path:
    """The world's own coordinator_state tree, or a copy with the gold config or the overriding coworker model."""
    live = world / "coordinator_state"
    gold = gold_world()
    vca_model = vca_model_override()
    # Read before the early return so a bad value fails the boot, not the first coworker call.
    effort = vca_effort()
    if not gold and not vca_model and effort == "default":
        cfg = json.loads((live / "config" / "config.json").read_text())
        # "default" removes an authored reasoning_effort, so stage a copy only when there is one.
        if not any(
            "reasoning_effort" in ((a.get("vca_harness_config") or {}).get("orchestrator_extra_args") or {})
            for a in (cfg.get("agents") or {}).values()
            if isinstance(a, dict)
        ):
            return live
    staged = scratch / "coordinator_state"
    shutil.copytree(live, staged)
    config = staged / "config" / "config.json"
    if gold:
        gold_config = world / "gold" / "coordinator_config.json"
        if not gold_config.is_file():
            raise RuntimeError(f"{GOLD_WORLD_ENV} is set but the world carries no {gold_config}")
        shutil.copy(gold_config, config)
        logger.info("Coordinator config: GOLD WORLD (scripted cast, zeroed clock)")
        return staged
    cfg = json.loads(config.read_text())
    for actor in (cfg.get("agents") or {}).values():
        harness = actor.get("vca_harness_config") if isinstance(actor, dict) else None
        if isinstance(harness, dict) and "orchestrator_model" in harness:
            if vca_model:
                harness["orchestrator_model"] = vca_model
            # The run's effort wins over a task-authored one; "default" removes the key.
            args = dict(harness.get("orchestrator_extra_args") or {})
            if effort == "default":
                args.pop("reasoning_effort", None)
            else:
                args["reasoning_effort"] = effort
            if args:
                harness["orchestrator_extra_args"] = args
            else:
                harness.pop("orchestrator_extra_args", None)
    config.write_text(json.dumps(cfg, indent=2))
    logger.info(f"Coworker model: {vca_model or '(as compiled)'}, reasoning effort: {effort}")
    return staged


def _unpack(src: Path, dest: Path, prefix: str | None = None) -> None:
    """Copy every file under `src` into `dest` through a tar round trip, so the `data` filter sets permissions and ownership."""
    if not src.is_dir():
        return
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile() as archive:
        with tarfile.open(fileobj=archive, mode="w") as tar:
            for path in sorted(src.rglob("*")):
                if path.is_file():
                    rel = str(path.relative_to(src))
                    tar.add(path, arcname=f"{prefix}/{rel}" if prefix else rel)
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode="r") as tar:
            for member in iter(tar.next, None):
                tar.extract(member, path=dest, filter="data")


def _seal_grading_state() -> None:
    """Strip group/other bits from app data so a non-root reader cannot see the grading state."""
    for path in (APPS_DATA, *APPS_DATA.rglob("*")):
        with contextlib.suppress(OSError):
            path.chmod(path.stat().st_mode & ~0o077)


async def run_hook(name: str, command: str) -> None:
    """Run a shell command in the world; raise if it fails or outlives HOOK_TIMEOUT_SECONDS.

    Completion is the process exiting, not its pipes closing: a hook that backgrounds a daemon leaves
    a child holding the pipes open. A timed-out or cancelled hook has its whole process group killed.
    """
    proc = await asyncio.create_subprocess_shell(
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=1024 * 1024,
        start_new_session=True,
    )
    stderr: list[str] = []

    async def drain(stream: asyncio.StreamReader | None, label: str, keep: list[str] | None) -> None:
        while stream is not None and (line := await stream.readline()):
            text = line.decode(errors="replace").rstrip("\n")
            if keep is not None:
                keep.append(text)
            logger.info(f"[{name}] {label}: {text}")

    drains = {
        asyncio.create_task(drain(proc.stdout, "stdout", None)),
        asyncio.create_task(drain(proc.stderr, "stderr", stderr)),
    }

    async def exited() -> None:
        while proc.returncode is None:
            await asyncio.sleep(_HOOK_POLL_SECONDS)

    async def stop() -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(exited(), timeout=_HOOK_STOP_WAIT_SECONDS)

    timed_out = False
    try:
        await asyncio.wait_for(exited(), timeout=HOOK_TIMEOUT_SECONDS)
    except TimeoutError:
        if proc.returncode is None:
            timed_out = True
            await stop()
    except asyncio.CancelledError:
        # Shielded so a second cancel cannot cut the stop short.
        if proc.returncode is None:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(asyncio.ensure_future(stop()))
        for task in drains:
            task.cancel()
        raise
    _, pending = await asyncio.wait(drains, timeout=_HOOK_DRAIN_GRACE_SECONDS)
    for task in pending:
        task.cancel()
    await asyncio.gather(*drains, return_exceptions=True)
    if timed_out:
        raise RuntimeError(f"{name} timed out after {HOOK_TIMEOUT_SECONDS:.0f}s")
    if proc.returncode != 0:
        raise RuntimeError(f"{name} failed with exit code {proc.returncode}: " + "\n".join(stderr))
    logger.info(f"{name} completed")


# The file changed between the listing and the read: deleted, a parent swapped for a file, itself swapped
# for a symlink (ELOOP, from O_NOFOLLOW) or a folder (opening a folder works, reading it fails).
_CHANGED_UNDER_US = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EISDIR})


def _iter_paths(root: Path, prefix: str):
    if not root.exists():
        return
    for path in root.rglob("*"):
        if path.is_file():
            yield path, f"{prefix}/{path.relative_to(root)}"


def _write_archive(part: Path) -> None:
    # The agent's code can read the log folder, so the archive is root-only from creation.
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    os.fchmod(fd, 0o600)
    with open(fd, "wb") as out, tarfile.open(fileobj=out, mode="w:gz") as tar:
        for prefix in SNAPSHOT_ROOTS:
            for path, arcname in _iter_paths(Path(f"/{prefix}"), prefix):
                _add_file(tar, path, arcname)


def _add_file(tar: tarfile.TarFile, path: Path, arcname: str) -> None:
    """Add one file as it is now; skip it if it vanished.

    A process the agent's code left running can still write, so a file may change between listing and
    read. The size is taken from the copied bytes so a file that grows mid-read cannot corrupt the
    archive. A symlink is archived as a link, never as its target's bytes, so the agent cannot pull
    a file from outside the drive into the graded snapshot.
    """
    with tempfile.SpooledTemporaryFile(_ARCHIVE_SPOOL_BYTES) as copy:
        try:
            info = tar.gettarinfo(path, arcname)
            if not info.issym():
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                with open(fd, "rb") as source:
                    shutil.copyfileobj(source, copy)
        except OSError as error:
            # Any other error (a full disk, an I/O error on a file still there) fails the snapshot.
            if error.errno not in _CHANGED_UNDER_US:
                raise
            logger.warning(
                f"final snapshot: {path} vanished or became a link or a folder while archiving ({error}); skipped"
            )
            return
        # A failure writing the archive is not skipped, so a cut-short archive is never published.
        if info.issym():
            tar.addfile(info)
            return
        info.size = copy.tell()
        copy.seek(0)
        tar.addfile(info, copy)


def final_snapshot_written() -> bool:
    """True only once the world has quiesced and the archive is renamed into place, so the coordinator's files are the day's whole record."""
    logs = os.environ.get(WORLD_LOGS_ENV)
    return bool(logs) and (Path(logs) / FINAL_SNAPSHOT_NAME).is_file()


async def write_final_snapshot(ended: AgentEnd | None = None) -> dict:
    """Archive /filesystem and /.apps_data to the world's log directory, once.

    In-flight tool calls and coworker turns finish first (up to QUIESCE_TIMEOUT_SECONDS). First writer
    wins and the write is atomic. `ended` is the runner's account of how the agent stopped; the world's
    own sign-off or day end outranks it.
    """
    log_dir = os.environ.get(WORLD_LOGS_ENV)
    if not log_dir:
        raise FileNotFoundError(f"{WORLD_LOGS_ENV} is not set; no world log directory")
    dest = Path(log_dir) / FINAL_SNAPSHOT_NAME
    async with _finalize_lock:
        if dest.exists():
            return {"written": False, "bytes": dest.stat().st_size}
        dest.parent.mkdir(parents=True, exist_ok=True)
        if ended is not None:
            get_coordinator().record_run_end(ended)
        await get_coordinator().quiesce(QUIESCE_TIMEOUT_SECONDS)
        try:
            await get_coordinator().finish_actions()
        except Exception as e:
            # The archive is still written: no snapshot would leave nothing to grade.
            logger.error(f"final snapshot: finishing the coordinator's actions failed: {e!r}")
            get_coordinator().record_world_fault(f"the last coordinator actions failed: {e!r}")
        part = dest.with_name(PARTIAL_SNAPSHOT_NAME)
        # An app dying mid-write patches the run end the archive may already have read, so rewrite
        # until no fault arrived during the write.
        while True:
            faults = get_coordinator().world_fault_count
            await asyncio.to_thread(_write_archive, part)
            if get_coordinator().world_fault_count == faults:
                break
        part.replace(dest)
        return {"written": True, "bytes": dest.stat().st_size}

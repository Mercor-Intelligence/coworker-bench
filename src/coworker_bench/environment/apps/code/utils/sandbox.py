"""Runs shell commands under the sandbox_fs.so LD_PRELOAD library, which blocks chosen paths.

`run_sandboxed_command(command, timeout, blocked_paths=...)` returns a `SandboxResult`.
"""

import ctypes
import errno
import json
import locale
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger
from utils.call_reaper import call_identity, children_by_parent, make_undumpable
from world_contract.clock import clock_path

# /proc would expose /proc/self/environ and reach blocked paths through /proc/self/root; /sys would disclose system configuration.
DEFAULT_BLOCKED_PATHS = ["/app", "/.apps_data", "/proc", "/sys"]

# A variable whose name contains one of these (case-insensitive) is scrubbed.
_SENSITIVE_ENV_SUBSTRINGS = (
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "TOKEN",
    "CREDENTIAL",
    "PRIVATE_KEY",
    "API_KEY",
    "APIKEY",
)

# Names scrubbed even though they match no substring above.
_SENSITIVE_ENV_NAMES = frozenset(
    {
        "AWS_ACCESS_KEY_ID",
        "DATABASE_URL",
        "REDIS_URL",
        "MONGO_URI",
        "MONGODB_URI",
        "CONNECTION_STRING",
        "DSN",
    }
)

# Suffixes of variables holding a service address, which can carry a credential (https://user:key@host).
_SENSITIVE_ENV_SUFFIXES = ("_BASE_URL", "_API_BASE")

DEFAULT_LIBRARY_PATH = "/app/lib/sandbox_fs.so"

_CALL_REAPER = Path(__file__).with_name("call_reaper.py")
# How long a stopped call may take to clean up before its processes are killed.
_STOP_GRACE_SECONDS = 2
# How long to wait for killed processes to die, and for the output pipes to end.
# A call returns within timeout + _STOP_GRACE_SECONDS + 3 * _KILL_GRACE_SECONDS.
_KILL_GRACE_SECONDS = 1

_PR_SET_CHILD_SUBREAPER = 36
_reapers_lock = threading.Lock()
_live_reapers: set[int] = set()
_is_subreaper: bool | None = None


@dataclass
class SandboxResult:
    stdout: str
    stderr: str
    return_code: int
    timed_out: bool = False
    error: str | None = None

    @property
    def success(self) -> bool:
        return self.return_code == 0 and not self.timed_out and self.error is None


def verify_sandbox_library_available(library_path: str = DEFAULT_LIBRARY_PATH) -> None:
    """Raise RuntimeError if the sandbox_fs.so library is missing. Call at server startup."""
    if not os.path.exists(library_path):
        raise RuntimeError(
            f"sandbox_fs.so is required for sandboxed code execution but was not found at {library_path}. "
            "Please compile and install it first using: "
            "mkdir -p /app/lib && gcc -shared -fPIC -O2 -o /app/lib/sandbox_fs.so sandbox_fs.c -ldl -lpthread"
        )
    logger.info(f"sandbox_fs.so library found at {library_path} - sandboxing enabled")


def _is_sensitive_env_var(name: str) -> bool:
    """True if the variable name suggests a key, password, token or connection string."""
    upper = name.upper()
    if upper in _SENSITIVE_ENV_NAMES or upper.endswith(_SENSITIVE_ENV_SUFFIXES):
        return True
    return any(pattern in upper for pattern in _SENSITIVE_ENV_SUBSTRINGS)


def _scrub_sensitive_env_vars(env: dict[str, str]) -> dict[str, str]:
    """A copy of `env` without likely secrets. Blocking /proc is not enough: os.environ is read from process memory."""
    scrubbed = {k: v for k, v in env.items() if not _is_sensitive_env_var(k)}
    removed = set(env.keys()) - set(scrubbed.keys())
    if removed:
        logger.debug(f"Scrubbed {len(removed)} sensitive env vars: {sorted(removed)}")
    return scrubbed


def build_sandbox_env(
    blocked_paths: list[str] | None = None,
    library_path: str = DEFAULT_LIBRARY_PATH,
    debug: bool = False,
    inherit_env: bool = True,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """The environment for a sandboxed command, with secrets scrubbed when it inherits this one."""
    paths = blocked_paths or DEFAULT_BLOCKED_PATHS

    if inherit_env:
        env = _scrub_sensitive_env_vars(os.environ.copy())
    else:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", "/tmp"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }

    # The command may not be able to read the server's HOME, which would make pip fail scanning it for
    # user-site packages. STATE_LOCATION, when set, names a writable folder for hosts with a read-only /tmp.
    state_location = os.environ.get("STATE_LOCATION", "")
    sandbox_home = os.path.join(state_location, "sandbox-home") if state_location else "/tmp"
    os.makedirs(sandbox_home, exist_ok=True)
    env["HOME"] = sandbox_home
    env["PYTHONUSERBASE"] = sandbox_home

    # The server's PYTHONPATH can send pip scanning blocked directories.
    env.pop("PYTHONPATH", None)

    # Packages live in the system Python, so drop mise and venv paths and put system paths first.
    current_path = env.get("PATH", "/usr/bin:/bin")
    path_parts = current_path.split(":")
    filtered_parts = [
        p for p in path_parts if not any(exclude in p for exclude in [".venv", "mise/installs", ".local/share/mise"])
    ]
    system_paths = [
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/local/sbin",
        "/usr/sbin",
        "/sbin",
    ]
    for sp in reversed(system_paths):
        if sp in filtered_parts:
            filtered_parts.remove(sp)
        filtered_parts.insert(0, sp)
    env["PATH"] = ":".join(filtered_parts)

    env["LD_PRELOAD"] = library_path
    env["SANDBOX_BLOCKED_PATHS"] = ":".join(paths)

    if debug:
        env["SANDBOX_DEBUG"] = "1"

    env.update(world_clock_env())

    if extra_env:
        env.update(extra_env)

    return env


def world_clock_env(wall_now: float | None = None) -> dict[str, str]:
    """The variables that show a call the world's time: SANDBOX_CLOCK_OFFSET, the seconds the sandbox
    library adds to the real clock, and TZ, the world's time zone. Empty when the world runs on real
    time or its clock file cannot be read, so the call sees the real clock."""
    try:
        state = json.loads(clock_path().read_text(encoding="utf-8"))
        if state.get("mode") != "virtual":
            return {}
        world_now = datetime.fromisoformat(state["virtual_now"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    if world_now.tzinfo is None:
        world_now = world_now.replace(tzinfo=UTC)
    offset = world_now.timestamp() - (time.time() if wall_now is None else wall_now)
    env = {"SANDBOX_CLOCK_OFFSET": f"{offset:.6f}"}
    zone = state.get("time_zone")
    if isinstance(zone, str) and zone and Path("/usr/share/zoneinfo", zone).is_file():
        env["TZ"] = zone
    return env


def _hand_to_call(root: str, uid: int, gid: int) -> None:
    """Make `uid` own everything under `root`, which root-run programs created and seeded.

    Works on directory file descriptors and never follows a symlink, so code changing the tree at the same
    moment cannot aim this outside it. A file with several hard links is left alone: another name may lie outside.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC

    def hand(name: str, dir_fd: int | None = None) -> None:
        # Change the opened descriptor, not the name, so the entry that was checked is the one changed.
        try:
            fd = os.open(name, flags, dir_fd=dir_fd)
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.ENXIO, errno.EACCES):
                return
            raise
        try:
            info = os.fstat(fd)
            if (info.st_uid, info.st_gid) != (uid, gid) and (stat.S_ISDIR(info.st_mode) or info.st_nlink == 1):
                os.fchown(fd, uid, gid)
        finally:
            os.close(fd)

    hand(root)
    for _, dirs, files, dir_fd in os.fwalk(root, follow_symlinks=False):
        for name in dirs + files:
            try:
                hand(name, dir_fd)
            except FileNotFoundError:
                pass


def run_sandboxed_command(
    command: str,
    timeout: int,
    working_dir: str = "/filesystem",
    blocked_paths: list[str] | None = None,
    library_path: str = DEFAULT_LIBRARY_PATH,
    debug: bool = False,
) -> SandboxResult:
    """Run a shell command with the sandbox_fs.so path blocking.

    The command has no network (a seccomp filter, see utils/call_reaper.py) and, when the server is root,
    runs as its own unprivileged user so it cannot open the memory of any world process (see call_identity).

    Every program the command starts is stopped when the call returns, including ones that detach
    (`&`, `nohup`, `setsid`) or kill the reaper (see utils/call_reaper.py and _sweep). The call returns
    within a few seconds of its timeout even if something holds its output pipes.
    """
    # Fail closed: LD_PRELOAD silently ignores a missing library and would run the command unsandboxed.
    if not os.path.exists(library_path):
        error_msg = f"Sandbox library not found at {library_path}. Refusing to execute command without sandboxing."
        logger.error(error_msg)
        return SandboxResult(
            stdout="",
            stderr="",
            return_code=-1,
            error=error_msg,
        )

    env = build_sandbox_env(
        blocked_paths=blocked_paths,
        library_path=library_path,
        debug=debug,
        inherit_env=True,
    )

    try:
        identity = call_identity()
        if identity:
            for root in {working_dir, env["HOME"]} - {"/tmp"}:  # the call writes to both; /tmp is open already
                _hand_to_call(root, *identity)
        else:
            logger.debug("Not running as root: the call runs as the same user as the server")
    except (OSError, ValueError) as e:
        error_msg = f"Could not set up the call's user: {e}. Refusing to execute command."
        logger.error(error_msg)
        return SandboxResult(stdout="", stderr="", return_code=-1, error=error_msg)

    logger.debug(f"Running sandboxed command: {command}")
    logger.debug(f"Working directory: {working_dir}")
    logger.debug(f"Blocked paths: {blocked_paths or DEFAULT_BLOCKED_PATHS}")

    try:
        make_undumpable()  # idempotent; also covers a server that did not call it at startup
    except OSError as e:
        error_msg = f"Could not protect the server's memory from the call: {e}. Refusing to execute command."
        logger.error(error_msg)
        return SandboxResult(stdout="", stderr="", return_code=-1, error=error_msg)

    if not _become_subreaper():
        error_msg = "Could not track the programs a call starts. Refusing to execute command."
        logger.error(error_msg)
        return SandboxResult(stdout="", stderr="", return_code=-1, error=error_msg)

    # call_reaper runs the shell and kills everything it started. It runs outside the sandbox because it
    # reads /proc, and puts the sandbox library back on the shell.
    env.pop("LD_PRELOAD")
    with _reapers_lock:  # a sweep in another call must not see this reaper before it is listed
        process = subprocess.Popen(
            [sys.executable, "-I", str(_CALL_REAPER), library_path, command],
            # Never the server's stdin: under the stdio transport that is the MCP channel.
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=working_dir,
            start_new_session=True,
        )
        _live_reapers.add(process.pid)
    stdout, stderr = _OutputReader(process.stdout), _OutputReader(process.stderr)

    timed_out, error = False, None
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out, error = True, f"Command timed out after {timeout} seconds"
        _stop(process)
    except Exception as e:
        logger.exception("Error running sandboxed command")
        error = str(e)
        _stop(process)
    finally:
        with _reapers_lock:
            _live_reapers.discard(process.pid)
        _sweep()

    # If something still holds the pipes, stop waiting and leave the reader threads behind.
    read_until = time.monotonic() + _KILL_GRACE_SECONDS
    out, err = _decode(stdout.read(read_until)), _decode(stderr.read(read_until))
    return SandboxResult(
        stdout=out,
        stderr=err,
        return_code=-1 if error else process.returncode,
        timed_out=timed_out,
        error=error,
    )


class _OutputReader:
    """Reads one output pipe on a daemon thread.

    Nothing closes the pipe while it is being read, which can deadlock. If a stray program keeps it open,
    the call returns anyway and the thread ends with the pipe.
    """

    def __init__(self, pipe) -> None:
        self._pipe = pipe
        self._chunks: list[bytes] = []
        self._thread = threading.Thread(target=self._read_all, daemon=True)
        self._thread.start()

    def _read_all(self) -> None:
        try:
            while chunk := os.read(self._pipe.fileno(), 65536):
                self._chunks.append(chunk)
        except OSError:
            pass
        finally:
            self._pipe.close()

    def read(self, deadline: float) -> bytes:
        """Everything read by `deadline` (a time.monotonic() value), or when the pipe ends."""
        self._thread.join(max(0.0, deadline - time.monotonic()))
        return b"".join(list(self._chunks))


def _decode(data: bytes) -> str:
    """Decode with the locale encoding and universal newlines; invalid bytes become U+FFFD, so a command that exited normally still reports success."""
    text = data.decode(locale.getpreferredencoding(False), errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _stop(process: subprocess.Popen) -> None:
    """Stop a running call within _STOP_GRACE_SECONDS + _KILL_GRACE_SECONDS.

    Asks the reaper to kill what the call started, then kills the reaper's process group if it is slow.
    Anything outside that group is left to _sweep.
    """
    process.terminate()
    try:
        process.wait(timeout=_STOP_GRACE_SECONDS)
        return
    except subprocess.TimeoutExpired:
        logger.error("Sandbox reaper did not stop in time; killing its process group")
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        process.kill()
    try:
        process.wait(timeout=_KILL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        logger.error(f"Sandbox reaper {process.pid} did not die; leaving it to the sweep")


def _become_subreaper() -> bool:
    """Make this server a child subreaper, once; returns whether it is one.

    The call's code can kill its own reaper (`kill -9 $PPID`) when it runs as the same user. Linux then hands
    the orphans to the nearest subreaper, which with this set is the server, so _sweep can find and kill them.
    """
    global _is_subreaper
    with _reapers_lock:
        if _is_subreaper is None:
            libc = ctypes.CDLL(None, use_errno=True)
            _is_subreaper = libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0
            if not _is_subreaper:
                logger.error(f"Could not become a child subreaper: {os.strerror(ctypes.get_errno())}")
        return _is_subreaper


def _sweep() -> None:
    """Kill every child of this server that is not a live reaper, with its descendants.

    Such a child is an orphan handed over when its call's reaper died (see _become_subreaper). Gives up
    after _KILL_GRACE_SECONDS.
    """
    me = os.getpid()
    give_up_at = time.monotonic() + _KILL_GRACE_SECONDS
    while True:
        with _reapers_lock:
            tree = children_by_parent()
            strays = [pid for pid in tree.get(me, []) if pid not in _live_reapers]
        if not strays:
            return
        for stray in strays:
            for pid in _tree_of(stray, tree):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            try:
                os.waitpid(stray, os.WNOHANG)
            except ChildProcessError:
                pass
        # Killing a stray hands its new children to this server; the next round gets them.
        if time.monotonic() > give_up_at:
            logger.error(f"Could not stop leftover processes {strays}")
            return
        time.sleep(0.01)


def _tree_of(pid: int, tree: dict[int, list[int]]) -> list[int]:
    found = [pid]
    for p in found:
        found.extend(tree.get(p, []))
    return found

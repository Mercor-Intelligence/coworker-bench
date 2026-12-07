"""The world of one desktop session: the world image's container, reached only through `docker exec`.

The container publishes no port. Tool calls run on the world's own Python, and the clock and the
final snapshot go through `curl` to 127.0.0.1, the only caller the world accepts for either
(`environment/utils/peer.py`).
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO

from coworker_bench.environment.utils.coworker_model import VCA_MODEL_ENV, vca_model_override
from coworker_bench.provider_env import LITELLM_PROXY, missing_key_error, provider_env
from coworker_bench.versions import VCA_MODEL

DEFAULT_IMAGE = "coworker-bench-base:local"
WORLD_PYTHON = "/app/runtimes/environment/.venv/bin/python"
WORLD_URL = "http://127.0.0.1:8080"
WORLD_DIR = "/app/world"
WORLD_LOGS = "/app/world-logs"
SNAPSHOT_IN_WORLD = f"{WORLD_LOGS}/final_snapshot.tar.gz"
# Labels the containers a desktop started, so the next one can remove leftovers.
LABEL = "coworker-bench-desktop"
BOOT_TIMEOUT_S = 1800
_BOOT_POLL_S = 2.0
# Passed on when set.
_TUNING_ENV = ("LLM_MAX_RETRIES", "LLM_BASE_BACKOFF", "OPENAI_REASONING_EFFORT")
# The world's files hold every coworker's brief; code the person runs is another user and must not read them.
_ENTRYPOINT = f"chmod -R go-rwx {WORLD_DIR} && exec bash /opt/coworker-bench/world_entrypoint.sh"


def coworker_model() -> str:
    return vca_model_override() or VCA_MODEL


def coworker_key_error() -> str | None:
    """Why the coworkers' model cannot be called from this shell, or None when its key is set."""
    return missing_key_error(coworker_model(), LITELLM_PROXY)


def passed_env() -> list[str]:
    """The variable names the world's container is given, each only when set here."""
    names = [*provider_env(coworker_model()), *LITELLM_PROXY, *_TUNING_ENV]
    return [name for name in dict.fromkeys(names) if os.environ.get(name, "").strip()]


class StreamPipe:
    """A process in the world with open stdin and stdout."""

    def __init__(self, proc: subprocess.Popen):
        if proc.stdin is None or proc.stdout is None:
            raise OSError("the process has no stdin/stdout pipe")
        self._proc, self._stdin, self._stdout = proc, proc.stdin, proc.stdout

    def write(self, text: str) -> None:
        self._stdin.write(text)
        self._stdin.flush()

    def chunks(self) -> Iterator[str]:
        yield from iter(self._stdout.readline, "")

    def close(self) -> None:
        self._proc.kill()


class DockerWorld:
    def __init__(self, image: str, name: str, owner: str):
        self.image, self.name, self.owner = image, name, owner

    def start(self, build: Path, log: IO[bytes]) -> None:
        """Create the container, copy the compiled task in, start it and wait for the world to boot.

        Raises RuntimeError when it does not boot."""
        env: list[str] = []
        for name in passed_env():
            env += ["-e", name]  # by name: the value comes from this process, never from the command line
        create = [
            "docker",
            "create",
            "--name",
            self.name,
            "--label",
            f"{LABEL}={self.owner}",
            "-e",
            "CB_WORLD_DESKTOP=1",
            "-e",
            f"CB_WORLD_LOGS={WORLD_LOGS}",
            "-e",
            f"{VCA_MODEL_ENV}={coworker_model()}",
            *env,
            "--entrypoint",
            "bash",
            self.image,
            "-c",
            _ENTRYPOINT,
        ]
        for argv in (
            create,
            ["docker", "cp", f"{build}/.", f"{self.name}:{WORLD_DIR}/"],
            ["docker", "start", self.name],
        ):
            if subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT).returncode != 0:
                raise RuntimeError(f"`{' '.join(argv[:2])}` failed; see boot.log")
        deadline = time.monotonic() + BOOT_TIMEOUT_S
        ready = ["sh", "-c", f"test -f {WORLD_LOGS}/.ready && curl -sf {WORLD_URL}/health"]
        while time.monotonic() < deadline:
            if self.exec(ready, timeout=30).returncode == 0:
                return
            state = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Running}}", self.name], capture_output=True, text=True
            )
            if state.stdout.strip() != "true":
                tail = self._boot_log()
                log.write(tail.encode())
                raise RuntimeError("the world stopped while booting; see boot.log")
            time.sleep(_BOOT_POLL_S)
        raise RuntimeError(f"the world did not boot in {BOOT_TIMEOUT_S} s")

    def _boot_log(self) -> str:
        logs = subprocess.run(["docker", "logs", "--tail", "40", self.name], capture_output=True, text=True)
        return (logs.stdout or "") + (logs.stderr or "")

    def exec(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess:
        return subprocess.run(["docker", "exec", self.name, *argv], capture_output=True, text=True, timeout=timeout)

    def stream(self, argv: list[str]) -> StreamPipe:
        return StreamPipe(
            subprocess.Popen(
                ["docker", "exec", "-i", self.name, *argv],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        )

    def http(self, method: str, path: str, body: dict | None = None, timeout: float = 180) -> tuple[int, bytes]:
        """One request to the world from inside its container: (status, body). Status 0: no answer."""
        argv = ["curl", "-s", "-X", method, "--max-time", str(int(timeout)), "-w", "\n%{http_code}"]
        if body is not None:
            argv += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
        try:
            done = self.exec([*argv, WORLD_URL + path], timeout=timeout + 15)
        except (subprocess.TimeoutExpired, OSError) as e:
            return 0, json.dumps({"error": str(e)}).encode()
        text, _, code = (done.stdout or "").rpartition("\n")
        return (int(code) if code.isdigit() else 0), text.encode()

    def copy_out(self, path: str, dest: Path) -> bool:
        """Copy one file out of the world; False when it is not there."""
        done = subprocess.run(["docker", "cp", f"{self.name}:{path}", str(dest)], capture_output=True)
        return done.returncode == 0 and dest.is_file()

    def down(self) -> None:
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=180)


def remove_leftovers(owner: str) -> None:
    """Remove the world containers an earlier desktop with this owner left running."""
    found = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={LABEL}={owner}"], capture_output=True, text=True
    )
    if ids := found.stdout.split():
        subprocess.run(["docker", "rm", "-f", *ids], capture_output=True)

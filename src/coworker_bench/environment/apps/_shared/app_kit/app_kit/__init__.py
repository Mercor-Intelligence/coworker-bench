"""Calls run one at a time, files saved whole, and edits by position checked against what the caller saw.

The rest of the kit is in its modules: `tool` (the result envelope), `caller` (who is calling) and
`inputs` (what an argument may hold). README.md describes all of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
import threading
from collections.abc import Callable, Hashable
from pathlib import Path
from typing import Any

__all__ = [
    "LastSeen",
    "run_one_at_a_time",
    "write_bytes",
    "write_json",
    "write_text",
]

# One lock for the whole app process, taken in the worker thread that does the work.
_CALL_LOCK = threading.RLock()


async def run_one_at_a_time[R](fn: Callable[..., R], /, *args: Any, **kwargs: Any) -> R | None:
    """Run the synchronous `fn` in a worker thread, after every earlier call in this app has finished.

    A call waits its turn in the worker thread. If its caller gives up while it waits (the request
    is cancelled), it never runs: a tool call the caller was told failed must not change files
    later. A call that has already started is left to finish, since stopping it halfway could leave
    a file half-changed.
    """
    gave_up = threading.Event()

    def run() -> R | None:
        with _CALL_LOCK:
            if gave_up.is_set():
                return None  # Nobody is waiting for this result.
            return fn(*args, **kwargs)

    try:
        return await asyncio.to_thread(run)
    except asyncio.CancelledError:
        gave_up.set()
        raise


def write_bytes(path: str | os.PathLike[str], data: bytes) -> None:
    """Replace the file at `path` with `data`, all at once."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        # mkstemp makes the file private; keep the old file's mode, or give a new file the usual one.
        os.chmod(tmp, target.stat().st_mode & 0o7777 if target.exists() else 0o644)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_text(path: str | os.PathLike[str], text: str, encoding: str = "utf-8") -> None:
    """Replace the file at `path` with `text`, all at once."""
    write_bytes(path, text.encode(encoding))


def write_json(path: str | os.PathLike[str], data: Any, **dumps_kwargs: Any) -> None:
    """Replace the file at `path` with `data` as JSON, all at once. Keyword arguments go to json.dumps."""
    write_text(path, json.dumps(data, **dumps_kwargs))


class LastSeen:
    """What each caller last saw of each file's layout, so an edit by position can be refused when the layout moved under the caller."""

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], Hashable] = {}

    def remember(self, caller: str, path: str, layout: Hashable) -> None:
        self._seen[(caller, path)] = layout

    def changed(self, caller: str, path: str, layout: Hashable) -> bool:
        """True when `caller` saw `path` before and its layout is different now.

        A caller that never looked at the file is not refused: it did not rely on old positions.
        """
        return self._seen.get((caller, path), layout) != layout

    def wrote(self, caller: str, path: str, before: Hashable, after: Hashable) -> None:
        """Record that `caller` changed `path` from layout `before` to `after`.

        The caller now knows the layout only if it knew it before: what it had seen plus its own
        change. A caller whose view was already old keeps it, so its own write never hides a
        change someone else made in between.
        """
        if not self.changed(caller, path, before):
            self._seen[(caller, path)] = after

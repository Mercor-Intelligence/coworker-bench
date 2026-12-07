"""`cb desktop`: serve the desktop for the tasks named on the command line.

    cb desktop examples/first-task [more task folders, or folders of them] [--port 8870] [--assistant]

Each task is compiled when its day starts and played in a container of the world image. Each
day's files are kept under --sessions-dir.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import sys
from pathlib import Path

from coworker_bench.desktop.server import DIST_DIR, WEB_DIR, serve
from coworker_bench.desktop.session import TASK_FILE, DesktopSession
from coworker_bench.desktop.world import DEFAULT_IMAGE, coworker_key_error, coworker_model, remove_leftovers
from coworker_bench.provider_env import LITELLM_PROXY, missing_key_error
from coworker_bench.versions import ASSISTANT_MODEL

DEFAULT_PORT = 8870
ASSISTANT_MODEL_ENV = "CB_ASSISTANT_MODEL"


def assistant_model() -> str:
    return os.environ.get(ASSISTANT_MODEL_ENV, "").strip() or ASSISTANT_MODEL


def find_tasks(paths: list[Path]) -> dict[str, Path]:
    """Folder name → task folder, for every path that is a task folder or holds task folders.

    Raises ValueError for a path with no task and for two tasks with one name, since the page asks by name."""
    found: dict[str, Path] = {}
    for path in paths:
        root = path.expanduser().resolve()
        if (root / TASK_FILE).is_file():
            here = [root]
        else:
            here = sorted(p.parent for p in root.glob(f"*/{TASK_FILE}")) if root.is_dir() else []
        if not here:
            raise ValueError(f"no {TASK_FILE} in {path} or in the folders directly under it")
        for task_dir in here:
            if task_dir.name in found and found[task_dir.name] != task_dir:
                raise ValueError(f"two tasks are named {task_dir.name}: {found[task_dir.name]} and {task_dir}")
            found[task_dir.name] = task_dir
    return found


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("tasks", type=Path, nargs="+", help="task folders, or folders that hold task folders")
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"the port on 127.0.0.1 (default {DEFAULT_PORT})"
    )
    parser.add_argument("--base-image", default=DEFAULT_IMAGE, help=f"the world's image (default {DEFAULT_IMAGE})")
    parser.add_argument(
        "--sessions-dir",
        type=Path,
        default=Path("~/cb-desktop-sessions"),
        help="where each played day is kept (default ~/cb-desktop-sessions)",
    )
    parser.add_argument("--no-grade", action="store_true", help="save each day's snapshot without grading it")
    parser.add_argument(
        "--assistant",
        action="store_true",
        help=f"put an AI assistant on the laptop ({ASSISTANT_MODEL}, or {ASSISTANT_MODEL_ENV})",
    )


def run(args: argparse.Namespace) -> int:
    try:
        tasks = find_tasks(args.tasks)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    if shutil.which("docker") is None:
        print("docker is not on PATH; the desktop runs each task's world in a container", file=sys.stderr)
        return 2
    if not (DIST_DIR / "index.html").is_file():
        print(f"the desktop's page is not built: run `npm ci && npm run build` in {WEB_DIR}", file=sys.stderr)
        return 2
    sessions_dir = args.sessions_dir.expanduser().resolve()
    sessions_dir.mkdir(parents=True, exist_ok=True)
    owner = str(args.port)
    remove_leftovers(owner)
    assistant = assistant_model() if args.assistant else None
    session = DesktopSession(
        tasks, sessions_dir, args.base_image, owner, grade=not args.no_grade, assistant_model=assistant
    )
    try:
        server = serve(session, args.port)
    except OSError as e:
        print(f"cannot listen on 127.0.0.1:{args.port}: {e}", file=sys.stderr)
        return 2
    print(
        f"desktop: http://127.0.0.1:{args.port}/  ({len(tasks)} task{'s' if len(tasks) != 1 else ''}, image {args.base_image})"
    )
    print(f"days are kept under {sessions_dir}")
    if problem := coworker_key_error():
        print(f"warning: the coworkers ({coworker_model()}) cannot be called yet: {problem}", file=sys.stderr)
    if assistant and (problem := missing_key_error(assistant, LITELLM_PROXY)):
        print(f"warning: the assistant cannot be called yet: {problem}", file=sys.stderr)
    # make `kill` and a closing terminal stop like Ctrl-C, so the live world is removed
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        session.shutdown()
        server.server_close()
    return 0

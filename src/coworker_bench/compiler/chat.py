"""Compile the chat seed: drop the raw authored chat data from the build and write the compiled overlay."""

from __future__ import annotations

import shutil
from pathlib import Path

from coworker_bench.compiler.chat_seed import build_runtime_chat


def build_chat_seed(task, build_dir, task_dir=None) -> None:
    # Raw authored messages must not become a second runtime seed next to the compiled overlay.
    raw_chat = Path(build_dir) / "seed_appsdata" / "chat"
    if raw_chat.is_dir():
        shutil.rmtree(raw_chat)
    build_runtime_chat(
        task,
        Path(task_dir) if task_dir is not None else None,
        Path(build_dir) / "chat_seed",
    )

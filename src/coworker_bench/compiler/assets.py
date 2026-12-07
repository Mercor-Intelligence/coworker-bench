"""Copy already-materialized seed content into build/; never generates anything."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

# App stores live under seed_appsdata/: only their app reads them, so elsewhere they are loose files.
APP_STORE_PATTERNS = (
    "mail/*.mbox",
    "mail/identities.json",
    "mail/directory.json",
    "chat/identities.json",
    "chat/Groups/*/*.json",
)


ASSET_PATHS = ("seed_filesystem", "seed_appsdata", "container_setup.sh")


def symlinks_in(root, names=ASSET_PATHS) -> list[str]:
    """Root-relative paths of every symlink at or under `root/<name>`, or in a folder on the way to it.
    Links are listed, never followed: a copy would pull in whatever they point at."""
    root = Path(root)
    out: list[str] = []
    for name in names:
        parts = Path(name).parts
        link = next(
            (Path(*parts[:i]).as_posix() for i in range(1, len(parts) + 1) if (root / Path(*parts[:i])).is_symlink()),
            None,
        )
        if link is not None:
            out.append(link)
            continue
        top = root / name
        if not top.is_dir():
            continue
        for folder, dirs, files in os.walk(top):
            out += [
                (Path(folder) / n).relative_to(root).as_posix()
                for n in (*dirs, *files)
                if (Path(folder) / n).is_symlink()
            ]
    return sorted(set(out))


def symlink_error(where, links: list[str]) -> str:
    return (
        f"{where}: symlinks are not allowed in a task's seed folders or its container_setup.sh, "
        f"because copying one copies whatever it points to: {', '.join(links)}. Replace each with "
        "the file or folder itself"
    )


def misplaced_app_stores(task_dir) -> list[str]:
    """App stores a task keeps outside seed_appsdata/, as task-relative paths."""
    task_dir = Path(task_dir)
    seed = task_dir / "seed_filesystem"
    out = sorted({str(p.relative_to(task_dir)) for pattern in APP_STORE_PATTERNS for p in seed.glob(pattern)})
    if (task_dir / "chat_seed").exists():
        out.append("chat_seed/")
    return out


def copy_assets(task_dir, build_dir) -> None:
    task_dir, build_dir = Path(task_dir), Path(build_dir)
    if misplaced := misplaced_app_stores(task_dir):
        raise ValueError(
            f"{task_dir}: app stores outside seed_appsdata/: {', '.join(misplaced)}. Move "
            "seed_filesystem/mail/ to seed_appsdata/mail/ and chat_seed/Groups/<space>/messages.json to "
            "seed_appsdata/chat/Groups/<space>/messages.json; chat identities and group_info.json are "
            "built from the manifest, so delete them"
        )
    if links := symlinks_in(task_dir):
        raise ValueError(symlink_error(task_dir, links))
    for name in ("seed_filesystem", "seed_appsdata"):
        src = task_dir / name
        if src.is_dir():
            shutil.copytree(src, build_dir / name, dirs_exist_ok=True)
    cs = task_dir / "container_setup.sh"
    if cs.exists():
        shutil.copy2(cs, build_dir / "container_setup.sh")

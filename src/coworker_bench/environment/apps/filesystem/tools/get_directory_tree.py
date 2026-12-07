import os
from typing import Annotated

from app_kit.tool import Refusal, kit_tool
from models.files import DirectoryTree, text_of
from pydantic import Field
from utils.path_utils import (
    PathTraversalError,
)
from utils.path_utils import (
    is_path_within_sandbox as _is_path_within_sandbox,
)
from utils.path_utils import (
    open_in_root as _open_in_root,
)
from utils.path_utils import (
    resolve_under_root as _resolve_under_root,
)
from utils.refusals import path_refusal

# Subfolders are opened through the parent's descriptor and never through a symlink, so a folder swapped
# for a symlink mid-read is not followed out of the caller's files.
_SUBFOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)

MAX_TREE_ENTRIES = 500


def _build_tree(
    folder: int,
    prefix: str,
    current_depth: int,
    max_depth: int,
    include_files: bool,
    show_size: bool,
    _counter: list[int] | None = None,
) -> list[str]:
    if _counter is None:
        _counter = [0]

    lines: list[str] = []

    if current_depth > max_depth:
        return lines

    if _counter[0] >= MAX_TREE_ENTRIES:
        return lines

    try:
        entries = list(os.scandir(folder))
    except PermissionError:
        lines.append(f"{prefix}[permission denied]")
        return lines
    except Exception as exc:
        lines.append(f"{prefix}[error: {exc!r}]")
        return lines

    # follow_symlinks=False: symlinks are skipped so none can escape the sandbox. is_dir() can raise OSError.
    dirs = []
    files = []
    for e in entries:
        try:
            if e.is_dir(follow_symlinks=False):
                dirs.append(e)
            elif e.is_file(follow_symlinks=False):
                files.append(e)
        except OSError:
            continue
    dirs.sort(key=lambda e: e.name.lower())
    files.sort(key=lambda e: e.name.lower())

    all_entries = dirs + (files if include_files else [])
    total = len(all_entries)
    dir_set = set(dirs)

    for idx, entry in enumerate(all_entries):
        if _counter[0] >= MAX_TREE_ENTRIES:
            lines.append(f"{prefix}... (truncated at {MAX_TREE_ENTRIES} entries)")
            break

        is_last = idx == total - 1
        connector = "└── " if is_last else "├── "
        child_prefix = "    " if is_last else "│   "

        _counter[0] += 1

        if entry in dir_set:
            lines.append(f"{prefix}{connector}{entry.name}/")
            if current_depth < max_depth:
                try:
                    child = os.open(entry.name, _SUBFOLDER, dir_fd=folder)
                except PermissionError:
                    lines.append(f"{prefix + child_prefix}[permission denied]")
                    continue
                except Exception as exc:
                    lines.append(f"{prefix + child_prefix}[error: {exc!r}]")
                    continue
                try:
                    lines.extend(
                        _build_tree(
                            child,
                            prefix + child_prefix,
                            current_depth + 1,
                            max_depth,
                            include_files,
                            show_size,
                            _counter,
                        )
                    )
                finally:
                    os.close(child)
        else:
            if show_size:
                try:
                    size = entry.stat(follow_symlinks=False).st_size
                    lines.append(f"{prefix}{connector}{entry.name} ({size} bytes)")
                except OSError:
                    lines.append(f"{prefix}{connector}{entry.name}")
            else:
                lines.append(f"{prefix}{connector}{entry.name}")

    return lines


@kit_tool(data=DirectoryTree, render=text_of)
def get_directory_tree(
    path: Annotated[
        str,
        Field(
            description="The folder to show, starting with '/' (for example, '/documents'). Default: '/', the top of your files. The first line is the folder. Each entry below it starts with '├── ', or '└── ' for the last one in its folder. Folder names end with '/'. With show_size, files end with '(N bytes)'. A path that is missing, outside your files or not the right kind is refused. An empty folder shows '(empty)'."
        ),
    ] = "/",
    max_depth: Annotated[
        int,
        Field(
            description="How many levels of folders to show. 1 shows only what is directly inside. Default: 3. From 1 to 10. A number outside that range is moved to the nearest end."
        ),
    ] = 3,
    include_files: Annotated[
        bool,
        Field(description="Show files as well as folders. Default: true. When false, only folders are shown."),
    ] = True,
    show_size: Annotated[
        bool,
        Field(description="Show each file's size in bytes, as 'name (N bytes)'. Default: false."),
    ] = False,
) -> DirectoryTree:
    """Show a folder and everything inside it as a tree."""
    if max_depth < 1:
        max_depth = 1
    elif max_depth > 10:
        max_depth = 10

    if not isinstance(path, str) or not path:
        raise Refusal("invalid_input", "Path is required and must be a string", field="path")

    if not path.startswith("/"):
        raise Refusal("invalid_input", "Path must start with /", field="path")

    try:
        base = _resolve_under_root(path)
    except PathTraversalError:
        raise path_refusal("access denied", path) from None

    if not os.path.lexists(base):
        raise path_refusal("not found", path)

    if not _is_path_within_sandbox(base):
        raise path_refusal("access denied", path)

    real_base = os.path.realpath(base)
    if not os.path.isdir(real_base):
        raise path_refusal("not a directory", path)

    if path == "/":
        lines = ["/"]
    else:
        lines = [f"{path}/"]

    try:
        folder = _open_in_root(real_base, os.O_RDONLY | os.O_DIRECTORY)
    except PathTraversalError:
        raise path_refusal("access denied", path) from None
    except NotADirectoryError:
        raise path_refusal("not a directory", path) from None
    except FileNotFoundError:
        raise path_refusal("not found", path) from None
    try:
        tree_lines = _build_tree(
            folder,
            "",
            current_depth=1,
            max_depth=max_depth,
            include_files=include_files,
            show_size=show_size,
        )
    finally:
        os.close(folder)

    lines.extend(tree_lines)

    if not tree_lines:
        if path == "/":
            lines.append(
                "(empty - the sandbox root contains no visible files or folders. "
                "Try a more specific path like '/documents' or '/data'.)"
            )
        else:
            lines.append("(empty)")

    return DirectoryTree(text="\n".join(lines))

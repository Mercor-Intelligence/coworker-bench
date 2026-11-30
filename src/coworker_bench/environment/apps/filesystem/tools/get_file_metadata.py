import mimetypes
import os
import stat
from typing import Annotated

from app_kit.tool import Refusal, kit_tool
from models.files import FileDetails, text_of
from pydantic import Field
from utils.path_utils import (
    PathTraversalError,
)
from utils.path_utils import (
    is_path_within_sandbox as _is_path_within_sandbox,
)
from utils.path_utils import (
    resolve_under_root as _resolve_under_root,
)
from utils.path_utils import (
    stat_in_root as _stat_in_root,
)
from utils.path_utils import (
    virtual_path_from_physical as _virtual_path_from_physical,
)
from utils.refusals import path_refusal
from utils.simclock import WorldClock


def _format_permissions(mode: int) -> str:
    perms = ""
    perms += "r" if mode & stat.S_IRUSR else "-"
    perms += "w" if mode & stat.S_IWUSR else "-"
    perms += "x" if mode & stat.S_IXUSR else "-"
    perms += "r" if mode & stat.S_IRGRP else "-"
    perms += "w" if mode & stat.S_IWGRP else "-"
    perms += "x" if mode & stat.S_IXGRP else "-"
    perms += "r" if mode & stat.S_IROTH else "-"
    perms += "w" if mode & stat.S_IWOTH else "-"
    perms += "x" if mode & stat.S_IXOTH else "-"
    return perms


def _format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    elif size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    elif size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    else:
        return f"{size / (1024 * 1024 * 1024):.1f} GB"


@kit_tool(data=FileDetails, render=text_of)
def get_file_metadata(
    file_path: Annotated[
        str,
        Field(
            description="The file or folder, starting with '/' (for example, '/documents/report.pdf'). '/' is the top of your files. Returns one line each for: path, type (file, directory or symlink), MIME type (files only), size, permissions, modified, accessed and changed times, inode, device and hard links. A path that is missing, outside your files or not the right kind is refused."
        ),
    ],
) -> FileDetails:
    """Get facts about a file or folder: its type, size, MIME type, permissions and times. Use it to check that a path exists."""
    if not isinstance(file_path, str) or not file_path:
        raise Refusal("invalid_input", "File path is required", field="file_path")

    if not file_path.startswith("/"):
        raise Refusal("invalid_input", "File path must start with /", field="file_path")

    try:
        target_path = _resolve_under_root(file_path)
    except PathTraversalError:
        raise path_refusal("access denied", file_path) from None

    try:
        if not _is_path_within_sandbox(target_path):
            raise path_refusal("access denied", file_path)

        # lstat-style, so a symlink is reported rather than followed.
        stat_result = _stat_in_root(target_path, follow_symlinks=False)
        is_link = stat.S_ISLNK(stat_result.st_mode)
        is_dir = stat.S_ISDIR(stat_result.st_mode)

        lines = []
        lines.append(f"Path: {file_path}")

        if is_link:
            # Resolve once and reuse real_path below, so the target cannot change between the check and the stat.
            real_path = os.path.realpath(target_path)
            is_within_sandbox = _is_path_within_sandbox(real_path)

            if not is_within_sandbox:
                lines.append("Type: symlink (target outside sandbox - access denied)")
                lines.append("Symlink target: (hidden - outside sandbox)")
                return FileDetails(text="\n".join(lines))
            try:
                link_target = os.readlink(target_path)
                if os.path.isabs(link_target):
                    link_target = _virtual_path_from_physical(link_target)
                lines.append("Type: symlink")
                lines.append(f"Symlink target: {link_target}")
            except OSError:
                lines.append("Type: symlink")
                lines.append("Symlink target: (unreadable)")
            try:
                stat_result = _stat_in_root(real_path)
                is_dir = stat.S_ISDIR(stat_result.st_mode)
            except OSError:
                return FileDetails(text="\n".join(lines))
        else:
            real_path = target_path
            lines.append(f"Type: {'directory' if is_dir else 'file'}")

        if not is_dir:
            mimetype, _ = mimetypes.guess_type(real_path)
            lines.append(f"MIME type: {mimetype or 'unknown'}")

        lines.append(f"Size: {stat_result.st_size} bytes ({_format_size(stat_result.st_size)})")
        lines.append(f"Permissions: {_format_permissions(stat_result.st_mode)} ({oct(stat_result.st_mode)[-3:]})")
        clock = WorldClock()
        lines.append(f"Modified: {clock.at(stat_result.st_mtime).isoformat()}")
        lines.append(f"Accessed: {clock.at(stat_result.st_atime).isoformat()}")
        lines.append(f"Created/Changed: {clock.at(stat_result.st_ctime).isoformat()}")

        lines.append(f"Inode: {stat_result.st_ino}")
        lines.append(f"Device: {stat_result.st_dev}")

        lines.append(f"Hard links: {stat_result.st_nlink}")

        return FileDetails(text="\n".join(lines))

    except PathTraversalError:
        raise path_refusal("access denied", file_path) from None
    except FileNotFoundError:
        raise path_refusal("not found", file_path) from None
    except PermissionError:
        raise path_refusal("permission denied", file_path) from None
    except OSError as exc:
        # A path through a file, a symlink loop or a name that is too long.
        raise Refusal("wrong_state", f"The path cannot be read ({type(exc).__name__}).") from exc

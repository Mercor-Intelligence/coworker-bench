import fnmatch
import os
import stat
from typing import Annotated

from app_kit.tool import Refusal, kit_tool
from models.files import FileSearch, file_search_text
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
from utils.path_utils import (
    virtual_path_from_physical as _get_relative_path,
)
from utils.refusals import path_refusal


@kit_tool(data=FileSearch, render=file_search_text)
def search_files(
    pattern: Annotated[
        str,
        Field(
            description="The pattern a file name must match. It matches the name only, not the folders above it. '*' matches any characters, '?' matches one character, and '[abc]' matches one of the characters listed. '**' does not search folders; use recursive for that. Examples: '*.json', 'report_*.csv', 'data_?.txt'. Returns 'Found N file(s) matching ...' and then one path per line, or 'No files matching ...'. A path that is missing, outside your files or not the right kind is refused."
        ),
    ],
    path: Annotated[
        str,
        Field(
            description="The folder to search in, starting with '/' (for example, '/documents'). Default: '/', the top of your files."
        ),
    ] = "/",
    recursive: Annotated[
        bool,
        Field(description="Search the folders inside it too. Default: true."),
    ] = True,
    max_results: Annotated[
        int,
        Field(
            description="The most files to return. Default: 100. 0 means no limit. When the limit is reached, '(Results limited to N)' is added at the end."
        ),
    ] = 100,
) -> FileSearch:
    """Find files whose names match a pattern, such as '*.csv'. The pattern uses * and ?, not regular expressions."""
    if not isinstance(pattern, str) or not pattern:
        raise Refusal("invalid_input", "Pattern is required and must be a string", field="pattern")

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

    matches = []
    count = 0

    try:
        # The folder is read through a descriptor opened inside the caller's files, and subfolders through
        # their parents' descriptors, so a folder swapped for a symlink after the check is never followed out.
        folder = _open_in_root(real_base, os.O_RDONLY | os.O_DIRECTORY)
    except PathTraversalError:
        raise path_refusal("access denied", path) from None
    except NotADirectoryError:
        raise path_refusal("not a directory", path) from None
    except FileNotFoundError:
        raise path_refusal("not found", path) from None

    try:
        if recursive:
            walk = os.fwalk(".", dir_fd=folder, follow_symlinks=False)
            for root, _dirs, files, root_fd in walk:
                for filename in files:
                    if fnmatch.fnmatch(filename, pattern):
                        full_path = os.path.normpath(os.path.join(real_base, root, filename))
                        # Skip symlinks pointing outside the sandbox.
                        if _is_link(filename, root_fd) and not _is_path_within_sandbox(full_path):
                            continue
                        rel_path = _get_relative_path(full_path)
                        matches.append(rel_path)
                        count += 1
                        if max_results > 0 and count >= max_results:
                            break
                if max_results > 0 and count >= max_results:
                    break
            walk.close()
        else:
            with os.scandir(folder) as entries:
                for entry in entries:
                    entry_path = os.path.join(real_base, entry.name)
                    if not fnmatch.fnmatch(entry.name, pattern):
                        continue
                    is_regular_file = entry.is_file(follow_symlinks=False)
                    is_valid_symlink = False
                    if entry.is_symlink():
                        if _is_path_within_sandbox(entry_path):
                            try:
                                is_valid_symlink = entry.is_file(follow_symlinks=True)
                            except OSError:
                                is_valid_symlink = False

                    if is_regular_file or is_valid_symlink:
                        rel_path = _get_relative_path(entry_path)
                        matches.append(rel_path)
                        count += 1
                        if max_results > 0 and count >= max_results:
                            break

    except PermissionError:
        raise path_refusal("permission denied", path) from None
    except OSError as exc:
        raise Refusal("wrong_state", f"The path cannot be read ({type(exc).__name__}).") from exc
    finally:
        os.close(folder)

    limited = max_results > 0 and count >= max_results
    return FileSearch(pattern=pattern, path=path, matches=matches, limited_to=max_results if limited else None)


def _is_link(name: str, dir_fd: int) -> bool:
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
    except OSError:
        return False

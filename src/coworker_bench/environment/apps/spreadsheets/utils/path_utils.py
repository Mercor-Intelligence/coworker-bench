"""Resolving the path of a file about to be created."""

import os

from mcp_tenancy import tenancy as fs_tenancy

# Per-actor mount-table engine (shared-filesystem tenancy); ACTOR_FS_TENANCY names the table.
PathTraversalError = fs_tenancy.ActorPathError


# Opening a resolved path: see mcp_tenancy.tenancy. These follow no symlink that leads out of the
# caller's files, including one the agent's code put in place after the path was checked.
makedirs_in_root = fs_tenancy.makedirs_in_root


def resolve_under_root(
    path: str,
    *,
    root: str | None = None,
    check_exists: bool = False,
    must_be_file: bool = False,
    must_be_dir: bool = False,
) -> str:
    return fs_tenancy.resolve_virtual_path(
        path,
        root=root,
        check_exists=check_exists,
        must_be_file=must_be_file,
        must_be_dir=must_be_dir,
    )


def resolve_new_file_path(
    directory: str,
    filename: str,
    *,
    root: str | None = None,
) -> str:
    """The resolved path for a new file; a separator in `filename` raises ValueError and a path that escapes the sandbox raises PathTraversalError."""
    if os.sep in filename or (os.altsep and os.altsep in filename):
        raise ValueError(f"Filename cannot contain path separators: {filename}")

    directory = directory.rstrip("/")
    if directory:
        path = f"{directory}/{filename}"
    else:
        path = filename

    return resolve_under_root(path, root=root)

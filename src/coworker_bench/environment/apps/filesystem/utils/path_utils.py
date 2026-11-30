import os
from os import PathLike

from app_kit.tool import Refusal
from mcp_tenancy import tenancy as fs_tenancy

PathTraversalError = fs_tenancy.ActorPathError


def resolve_under_root(
    path: str,
    *,
    root: str | None = None,
    check_exists: bool = False,
    must_be_file: bool = False,
    must_be_dir: bool = False,
) -> str:
    try:
        return fs_tenancy.resolve_virtual_path(
            path,
            root=root,
            check_exists=check_exists,
            must_be_file=must_be_file,
            must_be_dir=must_be_dir,
        )
    except PathTraversalError:
        raise
    except FileNotFoundError as exc:
        raise Refusal("not_found", str(exc)) from exc
    except ValueError as exc:
        raise Refusal("invalid_input", str(exc)) from exc


def is_path_within_sandbox(path: str | PathLike[str], root: str | None = None) -> bool:
    path_str = str(path)
    try:
        if os.path.isabs(path_str):
            return fs_tenancy.is_path_within_active_root(path_str, root=root)
        resolve_under_root(path_str, root=root)
    except Exception:
        return False
    return True


def validate_real_path(path: str | PathLike[str], root: str | None = None) -> str:
    real_path = os.path.realpath(path)
    if not is_path_within_sandbox(real_path, root=root):
        raise Refusal("forbidden", "Access denied: path resolves outside sandbox")
    return real_path


# Open or examine a checked path with these, never `open` or `os.stat`: the agent's code may have swapped
# something on the path for a symlink since the check. They follow no symlink leading outside the caller's
# files and raise PathTraversalError for one that does.
open_in_root = fs_tenancy.open_in_root
stat_in_root = fs_tenancy.stat_in_root


def virtual_path_from_physical(path: str | PathLike[str], root: str | None = None) -> str:
    return fs_tenancy.virtual_path_from_physical(path, root=root)

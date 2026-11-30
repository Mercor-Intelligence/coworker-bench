"""The refusals every spreadsheets tool gives for a file it cannot use, for a tab index, and for a
failure of its own."""

import os
from collections.abc import Iterator
from contextlib import contextmanager

from app_kit.tool import Refusal
from utils.path_utils import PathTraversalError, resolve_under_root
from world_contract.envelope import ErrorCode


def check_file_path(file_path: object, extension: str = ".xlsx", *, at: str = "") -> None:
    """Refuse a path that is empty, relative, or not a file of this kind. `at` is where the tool's
    arguments sit in the call ("input." for a tool that takes one `input` object)."""
    if not isinstance(file_path, str) or not file_path:
        raise Refusal("invalid_input", "File path is required", field=f"{at}file_path")
    if not file_path.startswith("/"):
        raise Refusal("invalid_input", "File path must start with /", field=f"{at}file_path")
    if not file_path.lower().endswith(extension):
        raise Refusal("invalid_input", f"File path must end with {extension}", field=f"{at}file_path")


def check_tab_index(tab_index: object, *, at: str = "") -> None:
    if not isinstance(tab_index, int) or tab_index < 0:
        raise Refusal("invalid_input", "Tab index must be a non-negative integer", field=f"{at}tab_index")


def resolved(file_path: str, *, at: str = "") -> str:
    """Where the caller's `file_path` is. A path that climbs out of the caller's files is refused; one
    under none of the caller's mounts raises FileNotFoundError."""
    try:
        return resolve_under_root(file_path)
    except PathTraversalError:
        raise Refusal("not_found", f"Invalid path: {file_path}", field=f"{at}file_path") from None


def existing_file(file_path: str, *, at: str = "") -> str:
    """Where the caller's `file_path` is, when a file is there."""
    target_path = resolved(file_path, at=at)
    if not os.path.exists(target_path):
        raise Refusal("not_found", f"File not found: {file_path}", field=f"{at}file_path")
    if not os.path.isfile(target_path):
        raise Refusal("invalid_input", f"Not a file: {file_path}", field=f"{at}file_path")
    return target_path


def tab_out_of_range(tab_index: int, sheet_count: int, *, at: str = "") -> Refusal:
    return Refusal(
        "not_found", f"Tab index {tab_index} is out of range. Available sheets: {sheet_count}", field=f"{at}tab_index"
    )


def failed(what: str, exc: BaseException, code: ErrorCode = "internal") -> Refusal:
    """A refusal for an unexpected failure: "<what> (<exception type>).". A formula recalculation
    that could not run is `unavailable`, and says why."""
    from utils.helpers import RecalculationError

    if isinstance(exc, RecalculationError):
        return Refusal("unavailable", f"{what}: {exc}")
    return Refusal(code, f"{what} ({type(exc).__name__}).")


@contextmanager
def refusing_failures() -> Iterator[None]:
    """Wrap a tool's body: a path under none of the caller's mounts is `not_found`, a value the tool
    cannot use, or a path that runs through a file, is `invalid_input`, and any other failure is
    `internal`."""
    try:
        yield
    except Refusal:
        raise
    except FileNotFoundError as exc:
        # A path under none of the caller's mounts: the message names only the path the caller gave.
        raise Refusal("not_found", str(exc) or "Not found.") from exc
    except ValueError as exc:
        raise Refusal("invalid_input", str(exc) or "Invalid value.") from exc
    except NotADirectoryError as exc:
        # A name on the way to the path is a file (mcp_tenancy's message names it).
        raise Refusal("invalid_input", f"{exc}.") from exc
    except Exception as exc:
        raise Refusal("internal", f"The tool failed ({type(exc).__name__}).") from exc

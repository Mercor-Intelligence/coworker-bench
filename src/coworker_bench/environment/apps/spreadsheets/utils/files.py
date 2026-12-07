"""Saving workbooks whole with their formula values, and refusing an edit by `tab_index` when the caller's last view of the tabs is out of date."""

import os
from io import BytesIO

from app_kit import LastSeen
from mcp_tenancy import current_actor_id, read_bytes_in_root, write_bytes_in_root
from openpyxl import load_workbook
from utils.helpers import recalculated

STALE_TABS = (
    "The workbook's tabs changed since you last read it, so tab indexes may now point at different "
    "tabs. Call list_tabs_in_spreadsheet again and use the new indexes."
)

_last_seen = LastSeen()


def read_file(target_path: str) -> bytes:
    """The bytes of the file at `target_path`, a path the caller's mounts resolved.

    Read without following a symlink that appeared after the path was checked: the agent's code can
    swap a file for one, and this app runs as root. Such a symlink raises PathTraversalError.
    """
    return read_bytes_in_root(target_path)


def remember_tabs(target_path: str, workbook) -> None:
    """Record that the caller has seen the workbook's tabs as they are now."""
    _last_seen.remember(current_actor_id(), target_path, tuple(workbook.sheetnames))


def tabs_moved(target_path: str, workbook) -> bool:
    """True when tabs were added, removed or renamed since the caller last read or wrote this workbook."""
    return _last_seen.changed(current_actor_id(), target_path, tuple(workbook.sheetnames))


def _tabs_on_disk(target_path: str) -> tuple[str, ...] | None:
    """The tabs of the workbook saved at `target_path`, or None when there is none to read."""
    if not os.path.isfile(target_path):
        return None
    try:
        workbook = load_workbook(BytesIO(read_file(target_path)), read_only=True)
    except Exception:  # noqa: BLE001 - an unreadable file has no layout to compare
        return None
    try:
        return tuple(workbook.sheetnames)
    finally:
        workbook.close()


def save_workbook(workbook, target_path: str) -> None:
    """Save the whole workbook at once, with every formula's value calculated.

    Raises RecalculationError, and leaves the file as it was, when the values cannot be calculated:
    a workbook whose formulas have no values reads as empty cells.
    """
    # Calls run one at a time, so the file on disk is the one this call loaded and changed.
    before = _tabs_on_disk(target_path)
    unsaved = BytesIO()
    workbook.save(unsaved)
    write_bytes_in_root(target_path, recalculated(unsaved.getvalue()))
    _last_seen.wrote(current_actor_id(), target_path, before, tuple(workbook.sheetnames))

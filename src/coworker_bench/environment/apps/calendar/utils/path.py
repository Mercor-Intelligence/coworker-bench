import os

from utils.config import CALENDAR_DATA_ROOT


def resolve_calendar_path(path: str) -> str:
    """The normalized absolute path of `path` under CALENDAR_DATA_ROOT."""
    path = path.lstrip("/")
    full_path = os.path.join(CALENDAR_DATA_ROOT, path)
    return os.path.normpath(full_path)

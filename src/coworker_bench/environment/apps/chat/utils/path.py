import os

from utils.config import CHAT_DATA_ROOT


def resolve_chat_path(path: str) -> str:
    """The normalized absolute path of `path` under CHAT_DATA_ROOT."""
    return os.path.normpath(os.path.join(CHAT_DATA_ROOT, path.lstrip("/")))

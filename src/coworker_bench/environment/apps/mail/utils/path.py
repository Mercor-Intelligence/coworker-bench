import os

from utils.config import MAIL_DATA_ROOT, MBOX_FILENAME
from world_contract.mailfmt import mailbox_path


def resolve_mail_path(path: str) -> str:
    """The normalized absolute path of `path` under MAIL_DATA_ROOT."""
    path = path.lstrip("/")
    full_path = os.path.join(MAIL_DATA_ROOT, path)
    return os.path.normpath(full_path)


def get_mbox_path() -> str:
    """The world's one mailbox, chosen by the rule in `world_contract.mailfmt`; MBOX_FILENAME when none exists yet."""
    return mailbox_path(resolve_mail_path(""), MBOX_FILENAME)

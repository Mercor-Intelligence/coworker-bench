"""Read a mailbox the way the mail app does, for the coordinator and the grader, and pick which file is the mailbox.

`Mbox` decodes the `From ` separator line as UTF-8 and `header_text` turns any header, including raw UTF-8 ones that `mailbox.mbox` returns as `email.header.Header`, into text. Standard library only.
"""

from __future__ import annotations

import mailbox
import os
from email.header import decode_header, make_header

_LINESEP = mailbox.linesep

# The mailbox a task seeds, and the one the mail app writes when nothing is seeded.
SEEDED_MAILBOX = "inbox.mbox"
DEFAULT_MAILBOX = "sent.mbox"


def mailbox_name(names) -> str | None:
    """The one mailbox among the file names in the mail folder: `inbox.mbox`, else the first `.mbox` by name, else None."""
    boxes = sorted(n for n in names if n.endswith(".mbox"))
    return SEEDED_MAILBOX if SEEDED_MAILBOX in boxes else (boxes[0] if boxes else None)


def mailbox_path(mail_root: str | os.PathLike[str], default: str = DEFAULT_MAILBOX) -> str:
    """The path of the world's mailbox in `mail_root` (`mailbox_name`), or of `default` when the
    folder holds none yet."""
    try:
        names = [e.name for e in os.scandir(mail_root) if e.is_file()]
    except OSError:
        names = []
    return os.path.join(mail_root, mailbox_name(names) or default)


class Mbox(mailbox.mbox):
    """`mailbox.mbox` that decodes the `From ` separator line as UTF-8."""

    def get_message(self, key):
        start, stop = self._lookup(key)
        self._file.seek(start)
        from_line = self._file.readline().replace(_LINESEP, b"").decode("utf-8", errors="replace")
        string = self._file.read(stop - self._file.tell())
        msg = self._message_factory(string.replace(_LINESEP, b"\n"))
        msg.set_unixfrom(from_line)
        msg.set_from(from_line[5:])
        return msg


def header_text(msg, name: str) -> str:
    """A header as plain text, MIME words and raw UTF-8 decoded; "" when absent. A header that
    cannot be decoded reads as its raw text."""
    raw = msg.get(name)
    if raw is None:
        return ""
    try:
        return str(make_header(decode_header(str(raw))))
    except Exception:  # noqa: BLE001 - an odd header reads raw rather than not at all
        return str(raw)

"""What an id may look like, and how a new one is made.

An id is an equality key, never joined into a path. A value that cannot be an id (not text, blank, too long, a control character) is refused; any other value is returned unchanged. Stdlib only.
"""

from __future__ import annotations

import re
import secrets
import unicodedata

MAX_ID = 256

_PREFIX_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


class InvalidId(ValueError):
    """A value that cannot be an id. `field` names the argument it was given for."""

    code = "invalid_input"

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def check_id(value: object, field: str) -> str:
    """`value` unchanged when it can be an id, else `InvalidId` naming `field`."""
    if not isinstance(value, str):
        raise InvalidId(field, f"{field} must be text")
    if not value.strip():
        raise InvalidId(field, f"{field} cannot be empty")
    if len(value) > MAX_ID:
        raise InvalidId(field, f"{field} is longer than {MAX_ID} characters")
    if any(unicodedata.category(ch) in ("Cc", "Cs") for ch in value):
        raise InvalidId(field, f"{field} cannot contain control characters")
    return value


def new_id(prefix: str) -> str:
    """`<prefix>_<16 hex characters>`, from `secrets`. No date, no host state, no user input."""
    if not _PREFIX_RE.fullmatch(prefix):
        raise ValueError(f"an id prefix is lowercase words joined by '_': {prefix!r}")
    return f"{prefix}_{secrets.token_hex(8)}"

"""Argument types that check a value before the tool body runs.

A failing value comes back as `invalid_input` (or `too_large` over a cap) with the argument's name. A tool may set a tighter cap with `MaxLen`, never a looser one.
"""

from __future__ import annotations

from dataclasses import dataclass
from email.utils import getaddresses
from typing import Annotated

from annotated_types import MaxLen
from pydantic import AfterValidator
from world_contract.ids import InvalidId, check_id

__all__ = [
    "LIMITS",
    "Email",
    "IdArg",
    "Limits",
    "Line",
    "NonBlank",
    "Text",
]


@dataclass(frozen=True)
class Limits:
    line: int = 998  # one-line text: subject, title, channel name, summary, emoji, location
    text: int = 1_000_000  # long text: mail body, post, description, document text
    list: int = 1_000  # items in one list argument (recipients, attendees, operations)
    email: int = 254  # one email address (RFC 5321 path limit)
    read: int = 100_000  # characters a read returns before it is cut


LIMITS = Limits()

_KEEP_IN_TEXT = frozenset("\t\n\r")


def _is_surrogate(ch: str) -> bool:
    return "\ud800" <= ch <= "\udfff"


def _no_controls(value: str) -> str:
    """Refuse NUL, lone surrogates and C0 controls other than tab, newline and carriage return."""
    for ch in value:
        if _is_surrogate(ch) or (ord(ch) < 0x20 and ch not in _KEEP_IN_TEXT):
            raise ValueError("cannot contain control characters")
    return value


def _no_controls_or_newlines(value: str) -> str:
    _no_controls(value)
    if "\n" in value or "\r" in value:
        raise ValueError("must be one line")
    return value


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("cannot be empty")
    return value


def _one_address(value: str) -> str:
    """The one address in `value`, lowercased. A display name is dropped."""
    _no_controls_or_newlines(value)
    found = getaddresses([value])
    if len(found) != 1:
        raise ValueError("must be exactly one email address")
    address = found[0][1].strip()
    local, at, domain = address.partition("@")
    if not (local and at and domain) or "@" in domain or any(c.isspace() for c in address):
        raise ValueError("must be an email address")
    return address.lower()


def _id(value: object) -> str:
    try:
        return check_id(value, "id")
    except InvalidId as bad:
        raise ValueError(bad.message.removeprefix("id ")) from None


Text = Annotated[str, MaxLen(LIMITS.text), AfterValidator(_no_controls)]
Line = Annotated[str, MaxLen(LIMITS.line), AfterValidator(_no_controls_or_newlines)]
NonBlank = AfterValidator(_not_blank)  # Annotated[Line, NonBlank]
Email = Annotated[str, MaxLen(LIMITS.email), AfterValidator(_one_address)]
IdArg = Annotated[str, AfterValidator(_id)]

"""What lies beside the laptop: who the person will deal with and the company's address book.

Everything is read from what the agent can read too: the seat's handbook, its inbox and the mail
directory.
"""

from __future__ import annotations

import json
import re

_NAME = r"[A-Z][a-z]+(?: [A-Z][a-zA-Z'-]+)+"
_HANDBOOK_PERSON_RE = re.compile(rf"^\s*[-*]\s+(?P<name>{_NAME})(?:[:,]\s*(?P<detail>.+?))?\.?\s*$")
_MANAGER_RE = re.compile(
    rf"(?:(?i:report to|reporting line)[\s:\u2014-]*|^\W*)(?P<name>{_NAME})(?:,\s*(?P<title>[^.(]+))?"
)


def _decoded(name: str) -> str:
    """An RFC 2047 display name in plain text; one that will not decode is kept as written."""
    from email.errors import HeaderParseError
    from email.header import decode_header, make_header

    if "=?" not in name:
        return name
    try:
        return str(make_header(decode_header(name)))
    except (HeaderParseError, UnicodeError, ValueError, LookupError):
        return name


def senders_to(mbox_text: str, directory_json: str, address: str) -> list[str]:
    """The From display names of the messages in `mbox_text` sent (To or Cc) to `address` or a list it is on.

    The mail app shows each caller only the messages they are on; this applies the same filter. The
    text is split by hand because `mailbox.mbox` reads `From_` lines as ASCII and fails on a
    non-ASCII address."""
    from email.parser import Parser
    from email.utils import getaddresses

    me = address.lower()
    try:
        lists = json.loads(directory_json or "{}").get("lists") or {}
    except (ValueError, AttributeError):
        lists = {}
    mine = {me} | {a.lower() for a, members in lists.items() if me in {str(m).lower() for m in members or []}}
    names = []
    for chunk in re.split(r"(?m)^From .*\n", mbox_text):
        try:
            message = Parser().parsestr(chunk, headersonly=True)
            recipients = {a.lower() for _, a in getaddresses(message.get_all("To", []) + message.get_all("Cc", []))}
            if not recipients & mine:
                continue
            name, sender = getaddresses([message.get("From", "")])[0]
        except Exception:  # noqa: BLE001 - one malformed message must not blank the papers
            continue
        if sender and sender.lower() != me:
            names.append(_decoded(name) or sender)
    return list(dict.fromkeys(names))


def people_of(handbook: str, senders: list[str], me: str) -> list[dict]:
    """The manager the handbook names, the people it lists, then anyone else who wrote to the seat."""
    people: dict[str, dict] = {}
    for line in handbook.splitlines():
        if re.search(r"report to|reporting line|assigns? your work", line, re.I):
            m = _MANAGER_RE.search(line.replace("**", ""))
            if m and m["name"] != me:
                people[m["name"]] = {
                    "name": m["name"],
                    "detail": (m["title"] or "").split(", assigns")[0].strip(" ,"),
                    "manager": True,
                    "from": "handbook",
                }
        else:
            m = _HANDBOOK_PERSON_RE.match(line)
            if m and m["name"] not in people and m["name"] != me:
                people[m["name"]] = {
                    "name": m["name"],
                    "detail": (m["detail"] or "").strip(),
                    "manager": False,
                    "from": "handbook",
                }
    for name in senders:
        if name and name != me and name not in people:
            people[name] = {"name": name, "detail": "", "manager": False, "from": "inbox"}
    return list(people.values())


def colleagues_of(directory_json: str, address: str) -> list[dict]:
    """The company's own addresses except the seat's, for address completion."""
    me = address.strip().lower()
    domain = me.rpartition("@")[2]
    try:
        addresses = json.loads(directory_json or "{}").get("addresses") or []
    except (ValueError, AttributeError):
        return []
    own = sorted({str(a).strip().lower() for a in addresses} - {me})
    return [{"name": _display_name(a), "address": a} for a in own if domain and a.endswith(f"@{domain}")]


def _display_name(address: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[._-]+", address.partition("@")[0]) if part)

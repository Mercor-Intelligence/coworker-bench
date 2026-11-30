import mailbox
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from email.header import Header, decode_header
from email.utils import getaddresses, parseaddr

from app_kit.tool import Refusal
from world_contract.mailfmt import Mbox

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)


def as_utc(dt: datetime | None) -> datetime:
    """A parsed mail timestamp as aware UTC. Naive values are taken as UTC; None maps to the epoch.

    Python cannot compare naive and aware datetimes, so one header without an offset would break sorting.
    """
    if dt is None:
        return _EPOCH_UTC
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class UTF8Mbox(Mbox):
    """`world_contract.mailfmt.Mbox` with a lock that waits."""

    def lock(self, _retries: int = 40, _backoff: float = 0.05):
        """Take the lock, retrying for about 2 s: coworkers woken together read the shared mailbox at once, and a clash would fail their turn."""
        last: Exception | None = None
        for _ in range(_retries):
            try:
                return super().lock()
            except mailbox.ExternalClashError as e:
                last = e
                time.sleep(_backoff)
        raise last if last is not None else mailbox.ExternalClashError("mbox lock: retries exhausted")


BUSY = "Mailbox is currently busy. Please try again in a moment."
LIST_BUSY = f"Failed to list mails: {BUSY}"


@contextmanager
def locked_mbox(path: str, busy: str | None = None) -> Iterator[UTF8Mbox]:
    """The mbox at `path`, locked for the block; a lock that cannot be taken is an `unavailable` refusal."""
    mbox = UTF8Mbox(path)
    try:
        try:
            mbox.lock()
        except (BlockingIOError, OSError):
            raise Refusal("unavailable", busy if busy is not None else "The mailbox is busy; try again.") from None
        try:
            yield mbox
        finally:
            mbox.unlock()
    finally:
        mbox.close()


def _decode_header(value) -> str:
    result: list[str] = []
    for data, charset in decode_header(value):
        if isinstance(data, bytes):
            result.append(
                data.decode(
                    charset if charset and charset != "unknown-8bit" else "utf-8",
                    errors="replace",
                )
            )
        else:
            result.append(data)
    return "".join(result)


def safe_get_header(message, name: str, default: str = "") -> str:
    value = message[name]
    if value is None:
        return default
    return _decode_header(value)


def parse_email_list(email_str) -> list[str]:
    """The addresses in an address header, read as the coordinator reads them: a quoted display name with a comma stays one address."""
    if not email_str:
        return []
    if isinstance(email_str, Header):
        email_str = _decode_header(email_str)
    return [email for _, email in getaddresses([str(email_str)]) if email]


def thread_of(message) -> str | None:
    """The thread of a stored mail: its X-Thread-ID, else its own Message-ID.

    Must match the coordinator's mail_recipients._reply_target_headers."""
    return safe_get_header(message, "X-Thread-ID").strip() or safe_get_header(message, "Message-ID").strip() or None


def parse_message_to_dict(message) -> dict:
    """A message as a dict that MailData validates."""
    to_list = parse_email_list(message.get("To", ""))
    cc_list = parse_email_list(message.get("Cc", "")) or None
    bcc_list = parse_email_list(message.get("Bcc", "")) or None

    # Seeds may name attachments only in the X-Attachments header, with no MIME parts.
    part_names = []
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_disposition() == "attachment":
                part_names.append(part.get_filename() or "attachment")
    if part_names:
        attachments = part_names
    else:
        attachments_str = message.get("X-Attachments", "")
        attachments = [a.strip() for a in attachments_str.split(",") if a.strip()] if attachments_str else None

    body = ""
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain":
                payload = part.get_payload(decode=True)
                if payload is not None:
                    body = payload.decode("utf-8", errors="ignore")
                    break
            elif part.get_content_type() == "text/html" and not body:
                payload = part.get_payload(decode=True)
                if payload is not None:
                    body = payload.decode("utf-8", errors="ignore")
    else:
        body = message.get_payload(decode=True)
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="ignore")
        elif body is None:
            body = ""

    date_str = message.get("Date", "")

    thread_id = thread_of(message)
    in_reply_to = message.get("In-Reply-To", None)
    references_str = message.get("References", "")
    references = references_str.split() if references_str else None

    return {
        "mail_id": message.get("Message-ID", ""),
        "timestamp": date_str,
        "from": parseaddr(safe_get_header(message, "From"))[1],
        "to": to_list,
        "subject": safe_get_header(message, "Subject"),
        "body": body,
        "body_format": message.get("X-Body-Format", "plain"),
        "cc": cc_list,
        "bcc": bcc_list,
        "attachments": attachments,
        "thread_id": thread_id,
        "in_reply_to": in_reply_to,
        "references": references,
    }

"""Resolve which stored message a reply answers."""

import os
from email.utils import parsedate_to_datetime

from app_kit.tool import Refusal
from models.mail import MailData, ReplyMailInput
from utils.directory import inbox_addresses
from utils.identity import message_visible_to
from utils.mail_ids import same_mail_id
from utils.mbox_utils import BUSY, as_utc, locked_mbox, parse_message_to_dict, thread_of
from utils.path import get_mbox_path


def _sent_at(message):
    raw = message.get("Date")
    try:
        return as_utc(parsedate_to_datetime(raw) if raw else None)
    except (TypeError, ValueError):
        return as_utc(None)


def _matches(message, original_mail_id: str | None, thread_id: str | None) -> bool:
    if original_mail_id is not None:
        return same_mail_id(message.get("Message-ID"), original_mail_id)
    # Must match the thread-root rule in the coordinator's mail_recipients._reply_target_headers.
    return same_mail_id(thread_of(message), thread_id)


def _not_found(original_mail_id: str | None, thread_id: str | None) -> Refusal:
    if original_mail_id is not None:
        return Refusal("not_found", f"Original mail not found with ID: {original_mail_id}")
    return Refusal("not_found", f"No mail found in thread: {thread_id}")


def load_reply_target(input: ReplyMailInput) -> MailData:
    """The message a reply answers: the one with that Message-ID, or the newest readable one in a thread.

    An unreadable message reads as not found. By thread it is skipped, so a hidden newer mail does not hide the thread."""
    original_mail_id = input.original_mail_id
    thread_id = input.thread_id
    mbox_path = get_mbox_path()

    if not os.path.exists(mbox_path):
        raise _not_found(original_mail_id, thread_id)

    with locked_mbox(mbox_path, BUSY) as mbox:
        me = inbox_addresses()
        newest = None
        for message in mbox:
            if not _matches(message, original_mail_id, thread_id):
                continue
            visible = message_visible_to(message, me)
            if thread_id is not None and not visible:
                continue
            sent_at = _sent_at(message)
            if newest is None or sent_at >= newest[0]:
                newest = (sent_at, visible, parse_message_to_dict(message))

    if newest is None or not newest[1]:
        raise _not_found(original_mail_id, thread_id)
    return MailData.model_validate(newest[2])

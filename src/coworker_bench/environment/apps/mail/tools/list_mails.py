import os
from email.utils import parseaddr, parsedate_to_datetime
from typing import Annotated

from app_kit.tool import kit_tool
from models.mail import MailListing, MailSummary, listing_text
from pydantic import Field
from utils.config import DEFAULT_LIST_LIMIT, MAX_LIST_LIMIT
from utils.directory import inbox_addresses
from utils.identity import message_visible_to
from utils.mbox_utils import LIST_BUSY, as_utc, locked_mbox, parse_email_list, safe_get_header, thread_of
from utils.path import get_mbox_path


@kit_tool(data=MailListing, render=listing_text)
def list_mails(
    limit: Annotated[
        int,
        Field(
            description="How many emails to return, newest first. Default: 50. From 1 to 100.",
            ge=1,
            le=100,
        ),
    ] = 50,
    offset: Annotated[
        int,
        Field(
            description="How many of the newest emails to skip. Default: 0. For example, offset=50 with limit=50 returns emails 51 to 100.",
            ge=0,
        ),
    ] = 0,
) -> MailListing:
    """List the emails you sent or received, newest first, a page at a time. Each entry shows
    its mail id, which read_mail takes."""
    if limit < 1:
        limit = DEFAULT_LIST_LIMIT
    if limit > MAX_LIST_LIMIT:
        limit = MAX_LIST_LIMIT

    if offset < 0:
        offset = 0

    mbox_path = get_mbox_path()

    if not os.path.exists(mbox_path):
        return MailListing(mails=[])

    with locked_mbox(mbox_path, LIST_BUSY) as mbox:
        me = inbox_addresses()
        messages_with_time = []
        for message in mbox:
            try:
                if not message_visible_to(message, me):
                    continue
                date_str = message.get("Date", "")
                try:
                    timestamp = parsedate_to_datetime(date_str)
                except Exception:
                    timestamp = None

                messages_with_time.append((message, timestamp, date_str))
            except Exception:
                continue

        # as_utc handles None and naive/aware mixes, so odd Date headers cannot raise TypeError.
        messages_with_time.sort(key=lambda x: as_utc(x[1]), reverse=True)

        paginated_messages = messages_with_time[offset : offset + limit]

        mail_summaries = []
        for message, _, date_str in paginated_messages:
            try:
                summary = MailSummary.model_validate(
                    {
                        "mail_id": message.get("Message-ID", ""),
                        "timestamp": date_str,
                        "from": parseaddr(safe_get_header(message, "From"))[1],
                        "to": parse_email_list(message.get("To", "")),
                        "cc": parse_email_list(message.get("Cc", "")) or None,
                        "subject": safe_get_header(message, "Subject"),
                        "thread_id": thread_of(message),
                        "in_reply_to": message.get("In-Reply-To", None),
                    }
                )
                mail_summaries.append(summary)
            except Exception:
                continue

    return MailListing(mails=mail_summaries)

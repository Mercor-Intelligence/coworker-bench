import logging
import os
import re
from datetime import datetime
from email.utils import parsedate_to_datetime

from app_kit.tool import Refusal, kit_tool
from models.mail import MailData, MailListing, MailSummary, SearchMailInput, listing_text
from utils.config import DEFAULT_LIST_LIMIT, MAX_LIST_LIMIT
from utils.directory import inbox_addresses
from utils.identity import message_visible_to
from utils.mail_ids import same_mail_id
from utils.mbox_utils import LIST_BUSY, as_utc, locked_mbox, parse_message_to_dict
from utils.path import get_mbox_path
from utils.simclock import world_zone

logger = logging.getLogger(__name__)

_BARE_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _parse_filter_date(raw: str, *, end_of_day: bool = False) -> datetime:
    """Parse a date filter to aware UTC, reading a value with no zone in the world's time zone.

    Mail timestamps are timezone-aware; a naive filter would raise on comparison and the per-message handler would swallow it.
    """
    if _BARE_DATE.fullmatch(raw.strip()):
        # A bare date covers the whole day, so before_date keeps the day it names.
        value = datetime.fromisoformat(raw.strip() + ("T23:59:59.999999" if end_of_day else "T00:00:00"))
    else:
        value = datetime.fromisoformat(raw)
    if value.tzinfo is None:
        value = value.replace(tzinfo=world_zone())
    return as_utc(value)


@kit_tool(data=MailListing, render=listing_text)
def search_mail(input: SearchMailInput) -> MailListing:
    """Search the emails you sent or received by sender, recipient, subject, date or thread.
    Returns the newest matches first."""
    from_email = input.from_email
    to_email = input.to_email
    subject = input.subject
    after_date = input.after_date
    before_date = input.before_date
    thread_id = input.thread_id
    limit = input.limit

    if limit < 1:
        limit = DEFAULT_LIST_LIMIT
    if limit > MAX_LIST_LIMIT:
        limit = MAX_LIST_LIMIT

    after_datetime = None
    before_datetime = None

    if after_date:
        try:
            after_datetime = _parse_filter_date(after_date)
        except ValueError:
            raise Refusal(
                "invalid_input", "Invalid after_date format. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS", field="after_date"
            ) from None

    if before_date:
        try:
            before_datetime = _parse_filter_date(before_date, end_of_day=True)
        except ValueError:
            raise Refusal(
                "invalid_input",
                "Invalid before_date format. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS",
                field="before_date",
            ) from None

    mbox_path = get_mbox_path()

    if not os.path.exists(mbox_path):
        return MailListing(mails=[])

    with locked_mbox(mbox_path, LIST_BUSY) as mbox:
        me = inbox_addresses()
        matching_messages = []
        for message in mbox:
            try:
                if not message_visible_to(message, me):
                    continue
                mail_data_dict = parse_message_to_dict(message)
                mail = MailData.model_validate(mail_data_dict)

                if from_email:
                    if from_email.lower() not in mail.from_email.lower():
                        continue

                if to_email:
                    if not any(to_email.lower() in recipient.lower() for recipient in [*mail.to, *(mail.cc or [])]):
                        continue

                if subject:
                    if subject.lower() not in mail.subject.lower():
                        continue

                if after_datetime or before_datetime:
                    try:
                        mail_datetime = as_utc(parsedate_to_datetime(mail.timestamp))
                    except Exception:
                        try:
                            mail_datetime = as_utc(datetime.fromisoformat(mail.timestamp))
                        except Exception:
                            continue

                    if after_datetime and mail_datetime < after_datetime:
                        continue
                    if before_datetime and mail_datetime > before_datetime:
                        continue

                if thread_id:
                    if not same_mail_id(mail.thread_id, thread_id):
                        continue

                try:
                    timestamp = parsedate_to_datetime(mail.timestamp)
                except Exception:
                    try:
                        timestamp = datetime.fromisoformat(mail.timestamp)
                    except Exception:
                        timestamp = None

                matching_messages.append((mail_data_dict, timestamp))

            except Exception as e:
                logger.warning(f"Failed to parse message: {e}")
                continue

    matching_messages.sort(key=lambda x: as_utc(x[1]), reverse=True)

    mail_summaries = []
    for mail_data_dict, _ in matching_messages[:limit]:
        try:
            summary = MailSummary.model_validate(mail_data_dict)
            mail_summaries.append(summary)
        except Exception:
            continue

    return MailListing(mails=mail_summaries)

import os
from typing import Annotated

from app_kit.inputs import IdArg
from app_kit.tool import Refusal, kit_tool
from models.mail import MailData, MailRead, StoredAttachment, read_text
from pydantic import Field, ValidationError
from utils.attachments import iter_stored_attachments
from utils.directory import inbox_addresses
from utils.identity import bcc_visible_to, message_visible_to
from utils.mail_ids import same_mail_id
from utils.mbox_utils import BUSY, locked_mbox, parse_message_to_dict
from utils.path import get_mbox_path


@kit_tool(data=MailRead, render=read_text)
def read_mail(
    mail_id: Annotated[
        IdArg,
        Field(
            description="The mail id of the email to read, such as '<unique-id@example.com>', from list_mails or search_mail."
        ),
    ],
) -> MailRead:
    """Read one email in full, with the names and sizes of its attachments."""
    not_found = Refusal("not_found", f"Mail not found with ID: {mail_id}")
    mbox_path = get_mbox_path()

    if not os.path.exists(mbox_path):
        raise not_found

    with locked_mbox(mbox_path, BUSY) as mbox:
        me = inbox_addresses()
        for message in mbox:
            msg_id = message.get("Message-ID")
            if same_mail_id(msg_id, mail_id):
                if not message_visible_to(message, me):
                    break
                # Real attachment parts are listed with sizes, so MailData's names-only list is dropped.
                mail_data_dict = parse_message_to_dict(message)
                # Only the sender sees the Bcc list.
                mail_data_dict["bcc"] = bcc_visible_to(message, mail_data_dict.get("bcc"), me)
                parts = iter_stored_attachments(message)
                if parts:
                    mail_data_dict["attachments"] = None
                try:
                    mail = MailData.model_validate(mail_data_dict)
                except ValidationError as e:
                    error_messages = "; ".join(f"{err['loc'][0]}: {err['msg']}" for err in e.errors())
                    raise Refusal("internal", f"Mail data validation failed: {error_messages}") from None
                return MailRead(
                    mail=mail,
                    stored_attachments=[StoredAttachment(name=name, size=len(data)) for name, data, _mt, _st in parts],
                )

    raise not_found

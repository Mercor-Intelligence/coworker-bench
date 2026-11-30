import os
from typing import Annotated

from app_kit.inputs import IdArg, Line, NonBlank
from app_kit.tool import Refusal, kit_tool
from models.mail import SavedAttachment
from pydantic import Field
from utils.attachments import (
    AttachmentError,
    find_stored_attachment,
    resolve_writable_dest,
    write_saved,
)
from utils.directory import inbox_addresses
from utils.identity import message_visible_to
from utils.mail_ids import same_mail_id
from utils.mbox_utils import BUSY, locked_mbox
from utils.path import get_mbox_path

NonBlankLine = Annotated[Line, NonBlank]


@kit_tool(data=SavedAttachment)
def save_attachment(
    mail_id: Annotated[
        IdArg,
        Field(description="The mail id of the email that has the attachment, from list_mails or read_mail."),
    ],
    name: Annotated[
        NonBlankLine,
        Field(description="The attachment's file name as read_mail shows it (for example, 'budget.xlsx')."),
    ],
    dest_path: Annotated[
        NonBlankLine,
        Field(
            description="Where to save the file in your files (for example, '/reports/budget.xlsx'). "
            "If you give a folder, the file keeps the attachment's own name."
        ),
    ],
) -> SavedAttachment:
    """Save an email attachment into your files, exactly as it was sent. Then the
    spreadsheet or code tools can open the saved copy."""

    not_found = Refusal("not_found", f"Mail not found with ID: {mail_id}")
    mbox_path = get_mbox_path()
    if not os.path.exists(mbox_path):
        raise not_found

    with locked_mbox(mbox_path, BUSY) as mbox:
        me = inbox_addresses()
        part = None
        matched_visible = False
        for message in mbox:
            if same_mail_id(message.get("Message-ID"), mail_id):
                if not message_visible_to(message, me):
                    break
                matched_visible = True
                part = find_stored_attachment(message, name)
                break

    if not matched_visible:
        raise not_found
    if part is None:
        raise Refusal("not_found", f"No attachment named {name!r} on mail {mail_id}", field="name")

    _pname, data, _mt, _st = part
    try:
        phys = resolve_writable_dest(dest_path)
    except AttachmentError as e:
        raise Refusal("invalid_input", f"{e}", field="dest_path") from None

    # A folder, or a path ending in "/", saves under the attachment's own name.
    saved_as = dest_path
    if dest_path.endswith("/") and os.path.lexists(phys) and not os.path.isdir(phys):
        raise Refusal(
            "invalid_input", f"{dest_path} names a folder, but {dest_path.rstrip('/')} is a file.", field="dest_path"
        )
    if dest_path.endswith("/") or os.path.isdir(phys):
        phys = os.path.join(phys, _pname)
        saved_as = f"{dest_path.rstrip('/')}/{_pname}"
    try:
        write_saved(phys, data)
    except AttachmentError as e:
        raise Refusal("invalid_input", f"{e}: {dest_path}", field="dest_path") from None
    except NotADirectoryError as e:
        raise Refusal("invalid_input", f"Cannot save to {dest_path}: {e}.", field="dest_path") from None
    except OSError as e:
        raise Refusal("internal", f"Could not write to {dest_path} ({type(e).__name__}).") from None

    return SavedAttachment(id=saved_as, name=_pname, size=len(data), dest_path=dest_path)

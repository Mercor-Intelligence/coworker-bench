import os
from typing import Annotated

from app_kit.inputs import IdArg
from app_kit.tool import Refusal, kit_tool
from models.mail import AttachmentView, view_text
from pydantic import Field
from utils.attachments import (
    _norm_name,
    attachment_text,
    human_size,
    iter_stored_attachments,
    paginate_text,
)
from utils.config import ATTACHMENT_PAGE_CHARS
from utils.directory import inbox_addresses
from utils.identity import message_visible_to
from utils.mail_ids import same_mail_id
from utils.mbox_utils import BUSY, locked_mbox
from utils.path import get_mbox_path


def _select(parts, name: str | None, item: int | None):
    """Pick one attachment by name (preferred) or 1-based item index; None if no match."""
    if name:
        want = _norm_name(name)
        for p in parts:
            if p[0] == want:
                return p
    if item is not None and 1 <= item <= len(parts):
        return parts[item - 1]
    return None


@kit_tool(data=AttachmentView, render=view_text)
def open_attachment(
    mail_id: Annotated[
        IdArg,
        Field(description="The mail id of the email that has the attachment."),
    ],
    name: Annotated[
        str | None,
        Field(description="The attachment's file name as read_mail shows it. Use this when you can."),
    ] = None,
    item: Annotated[
        int | None,
        Field(
            description="Which attachment to open by its place in the list, counting from 1. Use it if you do not have the name.",
            ge=1,
        ),
    ] = None,
    page: Annotated[
        int,
        Field(description="Which page of text to return, counting from 1. A page is about 4,000 characters.", ge=1),
    ] = 1,
) -> AttachmentView:
    """Read the text of an email attachment, one page at a time. The text loses layout and
    formatting. To work with the exact file, save it with save_attachment."""

    not_found = Refusal("not_found", f"Mail not found with ID: {mail_id}")
    mbox_path = get_mbox_path()
    if not os.path.exists(mbox_path):
        raise not_found

    with locked_mbox(mbox_path, BUSY) as mbox:
        me = inbox_addresses()
        parts = None
        matched_visible = False
        for message in mbox:
            if same_mail_id(message.get("Message-ID"), mail_id):
                if not message_visible_to(message, me):
                    break
                matched_visible = True
                parts = iter_stored_attachments(message)
                break

    if not matched_visible:
        raise not_found
    if not parts:
        raise Refusal("not_found", f"No attachments on mail {mail_id}")

    chosen = _select(parts, name, item)
    if chosen is None:
        names = ", ".join(f"{p[0]} ({human_size(len(p[1]))})" for p in parts)
        raise Refusal("not_found", f"attachment not found. This mail carries: {names}")

    pname, data, maintype, subtype = chosen
    mime_type = f"{maintype}/{subtype}"
    text = attachment_text(pname, data, maintype, subtype)
    if text is None:
        return AttachmentView(name=pname, mime_type=mime_type, size=len(data))

    paged = paginate_text(text, page, ATTACHMENT_PAGE_CHARS)
    if paged is None:
        total = max(1, (len(text) + ATTACHMENT_PAGE_CHARS - 1) // ATTACHMENT_PAGE_CHARS)
        raise Refusal("invalid_input", f"page {page} out of range ({pname} has {total} page(s))", field="page")
    chunk, total = paged

    return AttachmentView(name=pname, mime_type=mime_type, size=len(data), text=chunk, page=page, pages=total)

import os

from app_kit.tool import Refusal, kit_tool
from models.mail import ForwardMailInput, MailData, SendMailInput, SentMail
from pydantic import ValidationError
from tools.send_mail import _deliver
from utils.attachments import (
    AttachmentError,
    iter_stored_attachments,
    snapshot_attachments,
)
from utils.directory import inbox_addresses
from utils.identity import (
    caller_email,
    message_visible_to,
    unresolved_caller,
)
from utils.mail_ids import same_mail_id
from utils.mbox_utils import BUSY, locked_mbox, parse_message_to_dict
from utils.path import get_mbox_path


@kit_tool(data=SentMail)
def forward_mail(input: ForwardMailInput) -> SentMail:
    """Forward an email to one or more people, with an optional note of your own.

    The original's attachments go along exactly as they were received, even if a file of
    the same name was edited since. Any extra attachments are copied from your files at
    the moment you send."""
    original_mail_id = input.original_mail_id
    to_email = input.to_email
    body = input.body
    cc = input.cc
    bcc = input.bcc
    attachments = input.attachments
    body_format = input.body_format

    not_found = Refusal("not_found", f"Original mail not found with ID: {original_mail_id}")
    mbox_path = get_mbox_path()

    if not os.path.exists(mbox_path):
        raise not_found

    with locked_mbox(mbox_path, BUSY) as mbox:
        me = inbox_addresses()
        original_mail = None
        original_message = None
        for message in mbox:
            if same_mail_id(message.get("Message-ID"), original_mail_id):
                # Only a party to the mail may forward it; to anyone else it is not found.
                if not message_visible_to(message, me):
                    break
                original_message = message
                mail_data_dict = parse_message_to_dict(message)
                original_mail = MailData.model_validate(mail_data_dict)
                break

        if not original_mail:
            raise not_found

    subject = original_mail.subject
    if not subject.lower().startswith("fwd:"):
        subject = f"Fwd: {subject}"

    forwarded_body_parts = []

    if body:
        forwarded_body_parts.append(body)
        forwarded_body_parts.append("")
        forwarded_body_parts.append("---------- Forwarded message ---------")
    else:
        forwarded_body_parts.append("---------- Forwarded message ---------")

    forwarded_body_parts.append(f"From: {original_mail.from_email}")
    forwarded_body_parts.append(f"Date: {original_mail.timestamp}")
    forwarded_body_parts.append(f"Subject: {original_mail.subject}")
    forwarded_body_parts.append(f"To: {', '.join(original_mail.to)}")

    if original_mail.cc:
        forwarded_body_parts.append(f"CC: {', '.join(original_mail.cc)}")

    forwarded_body_parts.append("")
    forwarded_body_parts.append(original_mail.body)

    forwarded_body = "\n".join(forwarded_body_parts)

    # The forward is always sent as the caller; with no resolvable caller there is no address to send from.
    forward_from = caller_email()
    if forward_from is None:
        raise unresolved_caller("forward")

    # The original's stored bytes go along unchanged, then any new attachments.
    frozen = iter_stored_attachments(original_message) if original_message is not None else []
    try:
        new_snapshots = snapshot_attachments(attachments)
    except AttachmentError as att_error:
        raise Refusal("invalid_input", f"{att_error}", field="attachments") from None
    snapshots = frozen + new_snapshots

    # SendMailInput validates and normalizes the addresses; the message is then composed once with all parts.
    try:
        validated = SendMailInput(
            from_email=forward_from,
            to_email=to_email,
            subject=subject,
            body=forwarded_body,
            cc=cc,
            bcc=bcc,
            body_format=body_format,
        )
    except ValidationError as ve:
        first = ve.errors()[0] if ve.errors() else {}
        field = first.get("loc", ["field"])[0]
        msg = first.get("msg", "invalid")
        raise Refusal("invalid_input", f"{field}: {msg}", field=str(field)) from None

    return _deliver(
        from_email=validated.from_email,
        to_list=validated.to_email,
        subject=validated.subject,
        body=validated.body,
        body_format=validated.body_format,
        cc_list=validated.cc,
        bcc_list=validated.bcc,
        snapshots=snapshots,
    )

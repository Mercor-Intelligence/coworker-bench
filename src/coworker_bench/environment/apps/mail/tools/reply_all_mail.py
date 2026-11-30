from app_kit.tool import kit_tool
from models.mail import ReplyMailInput, SendMailInput, SentMail
from tools.send_mail import send_now
from utils.identity import caller_email, unresolved_caller
from utils.reply_target import load_reply_target


@kit_tool(data=SentMail)
def reply_all_mail(input: ReplyMailInput) -> SentMail:
    """Reply to the sender and to every To and Cc recipient of an email, except you. Bcc
    recipients are not included.

    Name the email by ``original_mail_id``, or name the conversation by ``thread_id`` to
    answer its newest email. Attachments are copied from your files at the moment you send."""
    body = input.body
    attachments = input.attachments
    body_format = input.body_format

    original_mail = load_reply_target(input)

    # The reply is always sent as the caller; with no resolvable caller there is no address to send from.
    caller = caller_email()
    if caller is None:
        raise unresolved_caller("reply all")
    reply_from = caller

    # Sender, then To, then Cc, deduped, without the caller. On your own mail the caller drops out as sender.
    recipients: list[str] = []
    for addr in [original_mail.from_email, *original_mail.to, *(original_mail.cc or [])]:
        low = addr.lower()
        if low == caller:
            continue
        if addr not in recipients:
            recipients.append(addr)

    reply_to = recipients[0] if recipients else original_mail.from_email
    cc_list = recipients[1:]

    subject = original_mail.subject
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"

    thread_id = original_mail.thread_id or original_mail.mail_id

    references = original_mail.references or []
    if original_mail.mail_id not in references:
        references = references + [original_mail.mail_id]

    return send_now(
        SendMailInput(
            from_email=reply_from,
            to_email=reply_to,
            subject=subject,
            body=body,
            cc=cc_list if cc_list else None,
            attachments=attachments,
            body_format=body_format,
            thread_id=thread_id,
            in_reply_to=original_mail.mail_id,
            references=references,
        )
    )

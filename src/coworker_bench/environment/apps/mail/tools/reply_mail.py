from app_kit.tool import kit_tool
from models.mail import ReplyMailInput, SendMailInput, SentMail
from tools.send_mail import send_now
from utils.identity import caller_email, unresolved_caller
from utils.reply_target import load_reply_target


@kit_tool(data=SentMail)
def reply_mail(input: ReplyMailInput) -> SentMail:
    """Reply to the sender of an email. If you sent the email yourself, the reply goes to
    its To recipients.

    Name the email by ``original_mail_id``, or name the conversation by ``thread_id`` to
    answer its newest email. Attachments are copied from your files at the moment you send."""
    body = input.body
    attachments = input.attachments
    body_format = input.body_format

    original_mail = load_reply_target(input)

    # The reply is always sent as the caller; with no resolvable caller there is no address to send from.
    caller = caller_email()
    if caller is None:
        raise unresolved_caller("reply")
    reply_from = caller

    # Replying to your own mail goes to its original recipients, not back to yourself.
    if original_mail.from_email.lower() == caller:
        reply_to = [a for a in original_mail.to if a.lower() != caller] or [original_mail.from_email]
    else:
        reply_to = [original_mail.from_email]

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
            attachments=attachments,
            body_format=body_format,
            thread_id=thread_id,
            in_reply_to=original_mail.mail_id,
            references=references,
        )
    )

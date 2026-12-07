import re
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid

from app_kit.tool import Refusal, kit_tool
from models.mail import SendMailInput, SentMail, bounce_notice
from utils.attachments import (
    AttachmentError,
    add_attachments_to_message,
    snapshot_attachments,
)
from utils.directory import BOUNCE_LOCAL_PART, LIVE_HEADER, inbox_addresses, known_addresses
from utils.identity import caller_email, caller_has_no_mailbox, message_visible_to
from utils.mail_ids import same_mail_id
from utils.mbox_utils import locked_mbox, thread_of
from utils.path import get_mbox_path
from utils.simclock import now as clock_now

EMAIL_PATTERN = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")


def _is_valid_email(email: str) -> bool:
    return bool(EMAIL_PATTERN.match(email))


def _check_email_list(emails: list[str], field_name: str) -> None:
    for email in emails:
        if not _is_valid_email(email):
            raise Refusal("invalid_input", f"{field_name}: Invalid email address: {email}", field=field_name)


def compose_and_store(
    *,
    from_email: str,
    to_list: list[str],
    subject: str,
    body: str,
    body_format: str = "plain",
    cc_list: list[str] | None = None,
    bcc_list: list[str] | None = None,
    thread_id: str | None = None,
    in_reply_to: str | None = None,
    references: list[str] | None = None,
    snapshots: list[tuple[str, bytes, str, str]] | None = None,
    joins_thread: bool = True,
) -> SentMail:
    """Build the MIME message with its attachment parts and append it to the mbox."""
    cc_list = cc_list or []
    bcc_list = bcc_list or []
    snapshots = snapshots or []
    timestamp = clock_now()
    attachment_names = [name for name, _data, _mt, _st in snapshots]

    msg = EmailMessage()
    msg["From"] = from_email
    msg["To"] = ", ".join(to_list)
    msg["Subject"] = subject
    msg["Date"] = format_datetime(timestamp)
    msg["Message-ID"] = make_msgid(domain=from_email.split("@")[-1])
    msg[LIVE_HEADER] = "true"

    mail_id = msg["Message-ID"]

    # An answer with no thread_id joins the answered mail's thread, which is looked up under the lock below.
    # A bounce gets its own thread: only the sender can read it, so as a thread's newest mail it would hide
    # the thread from everyone else and make the sender's reply by thread go to the mailer-daemon.
    if thread_id:
        msg["X-Thread-ID"] = thread_id
    elif not in_reply_to or not joins_thread:
        msg["X-Thread-ID"] = mail_id

    # An answer with no references of its own carries the answered mail's chain plus that mail's id,
    # as reply_mail does. The chain needs the mailbox too, so the header written here holds only
    # `in_reply_to` and is completed below, under the lock.
    inherits_references = bool(in_reply_to) and not references
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        if not references:
            references = [in_reply_to]
        elif in_reply_to not in references:
            references = references + [in_reply_to]

    if references:
        msg["References"] = " ".join(references)

    msg["X-Body-Format"] = body_format

    if cc_list:
        msg["Cc"] = ", ".join(cc_list)
    if bcc_list:
        msg["Bcc"] = ", ".join(bcc_list)
    if attachment_names:
        msg["X-Attachments"] = ", ".join(attachment_names)

    if body_format == "html":
        msg.set_content(body, subtype="html")
    else:
        msg.set_content(body)

    add_attachments_to_message(msg, snapshots)

    with locked_mbox(get_mbox_path()) as mbox:
        answered = _answered(mbox, in_reply_to) if in_reply_to else None
        if msg["X-Thread-ID"] is None:
            msg["X-Thread-ID"] = (thread_of(answered) if answered is not None else None) or in_reply_to.strip()
        if inherits_references and answered is not None:
            msg.replace_header("References", " ".join(_chain_through(answered, in_reply_to)))
        mbox.add(msg)
        mbox.flush()

    recipients = [*to_list, *cc_list, *bcc_list]
    return SentMail(id=mail_id, recipients=recipients)


def _answered(mbox, in_reply_to: str):
    """The visible stored mail `in_reply_to` names, if any."""
    inbox = inbox_addresses()
    for message in mbox:
        if same_mail_id(message.get("Message-ID"), in_reply_to) and message_visible_to(message, inbox):
            return message
    return None


def _chain_through(answered, in_reply_to: str) -> list[str]:
    """The answered mail's References, then its own id, which a reply's References repeat."""
    chain = str(answered.get("References") or "").split()
    return chain if any(same_mail_id(ref, in_reply_to) for ref in chain) else [*chain, in_reply_to]


def _deliver(**mail) -> SentMail:
    """Store the mail for the recipients the world defines and bounce the rest to the sender."""
    directory = known_addresses()
    recipients = [*mail["to_list"], *(mail.get("cc_list") or []), *(mail.get("bcc_list") or [])]
    undelivered = [] if directory is None else list(dict.fromkeys(a for a in recipients if a.lower() not in directory))
    if not undelivered:
        return compose_and_store(**mail)
    sent_to = [a for a in recipients if a.lower() in directory]
    stored = compose_and_store(**mail) if sent_to else None
    sender = mail["from_email"]
    compose_and_store(
        from_email=f"{BOUNCE_LOCAL_PART}@{sender.split('@')[-1]}",
        to_list=[sender],
        subject=f"Undeliverable: {mail['subject']}",
        body=(
            f"Delivery failed permanently to: {', '.join(undelivered)}\n"
            "No such address exists in this organisation's directory.\n\n"
            f"----- Original message -----\nSubject: {mail['subject']}\n\n{mail['body']}"
        ),
        in_reply_to=stored.id if stored else None,
        joins_thread=False,
    )
    if stored is None:
        raise Refusal("invalid_input", f"Mail NOT delivered to anyone. {bounce_notice(undelivered)}")
    return stored.model_copy(update={"recipients": sent_to, "undelivered": undelivered})


@kit_tool(data=SentMail)
def send_mail(input: SendMailInput) -> SentMail:
    """Send a new email. Pass to_email, subject and body. It is sent from your own address.

    Attachments are copied from your files at the moment you send, so later edits to a
    file do not change what was sent."""
    return send_now(input)


def send_now(input: SendMailInput) -> SentMail:
    """send_mail's work, in the calling thread. reply_mail and reply_all_mail call it inside their own turn."""
    from_email = input.from_email
    to_email = input.to_email
    subject = input.subject
    body = input.body
    cc = input.cc
    bcc = input.bcc
    attachments = input.attachments
    body_format = input.body_format
    thread_id = input.thread_id
    in_reply_to = input.in_reply_to
    references = input.references

    if from_email is not None and not _is_valid_email(from_email):
        raise Refusal("invalid_input", "from_email: Invalid email address", field="from_email")

    # An identified caller can send only as themselves, so mail never appears written by a coworker.
    if caller_has_no_mailbox():
        raise Refusal(
            "forbidden",
            "from_email: you have no mailbox in this workplace, so you cannot send mail",
            field="from_email",
        )
    caller = caller_email()
    if from_email is None:
        if caller is None:
            raise Refusal(
                "invalid_input", "from_email: required when the caller has no mailbox of its own", field="from_email"
            )
        from_email = caller
    if caller and from_email.lower() != caller:
        raise Refusal(
            "forbidden",
            f"from_email: you can only send from your own address, {caller}",
            field="from_email",
        )

    to_list = [to_email] if isinstance(to_email, str) else to_email

    if not to_list:
        raise Refusal("invalid_input", "to_email: At least one recipient is required", field="to_email")

    _check_email_list(to_list, "to_email")

    cc_list_normalized = [cc] if isinstance(cc, str) else (cc or [])
    bcc_list_normalized = [bcc] if isinstance(bcc, str) else (bcc or [])

    _check_email_list(cc_list_normalized, "cc")
    _check_email_list(bcc_list_normalized, "bcc")

    # Snapshot before composing, so a bad attachment path fails the whole send.
    try:
        snapshots = snapshot_attachments(attachments)
    except AttachmentError as att_error:
        raise Refusal("invalid_input", f"{att_error}", field="attachments") from None

    return _deliver(
        from_email=from_email,
        to_list=to_list,
        subject=subject,
        body=body,
        body_format=body_format,
        cc_list=cc_list_normalized,
        bcc_list=bcc_list_normalized,
        thread_id=thread_id,
        in_reply_to=in_reply_to,
        references=references,
        snapshots=snapshots,
    )

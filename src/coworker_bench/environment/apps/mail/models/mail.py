import re
from re import Pattern
from typing import Annotated, ClassVar, Literal

from app_kit.inputs import IdArg, Line, NonBlank, Text
from mcp_schema import FlatBaseModel
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from utils.attachments import human_size


class SendMailInput(FlatBaseModel):
    """The email to send."""

    model_config = ConfigDict(extra="forbid")

    from_email: str | None = Field(
        None,
        description="Your own email address. Leave it unset to send from it; you can send only from your own address.",
    )
    to_email: str | list[str] = Field(
        ...,
        description="Who to send to: one address, a comma-separated list, or a list of addresses. Mail to an address the workplace does not have is not delivered, and a bounce comes back to you.",
    )
    subject: Annotated[Line, NonBlank] = Field(
        ..., description="The subject line. It must not be empty. At most 998 characters."
    )
    body: Text = Field(..., description="The text of the email.")
    cc: str | list[str] | None = Field(
        None, description="Who to copy (Cc): one address, a comma-separated list, or a list of addresses."
    )
    bcc: str | list[str] | None = Field(
        None,
        description="Who to copy without the others seeing (Bcc): one address, a comma-separated list, or a list of addresses.",
    )
    attachments: list[str] | None = Field(
        None,
        description="Files to attach. Each path is a file in your files, such as '/reports/budget.xlsx'. The file is copied into the email when you send it, so later edits to the file do not change it. At most 10 files of 5 MB each.",
    )
    body_format: Literal["plain", "html"] = Field(
        default="plain", description="'plain' (the default) for plain text, or 'html'."
    )
    thread_id: str | None = Field(
        None,
        description="The thread to put this email in, as a thread id from list_mails or search_mail. Leave it unset to start a new thread. To answer an email, reply_mail is simpler.",
    )
    in_reply_to: str | None = Field(
        None,
        description="The mail id of the email this one answers.",
    )
    references: list[str] | None = Field(
        None,
        description="The mail ids of earlier emails in the thread, oldest first. in_reply_to is added if it is missing.",
    )

    _EMAIL_PATTERN: ClassVar[Pattern[str]] = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")

    @field_validator("from_email")
    @classmethod
    def _validate_from_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value or not cls._EMAIL_PATTERN.match(value):
            raise ValueError("Invalid from_email address")
        return value

    @field_validator("thread_id")
    @classmethod
    def _stripped_thread_id(cls, value: str | None) -> str | None:
        # Canonical X-Thread-ID form: search_mail filters the stored header verbatim.
        if value is None:
            return None
        return value.strip() or None

    @classmethod
    def _normalize_address_list(cls, value: str | list[str] | None, field: str) -> list[str] | None:
        """Split comma-joined strings into addresses and validate each one."""
        if value is None:
            return None
        if isinstance(value, str):
            emails = [part.strip() for part in value.split(",") if part.strip()]
        elif isinstance(value, list):
            emails = []
            for item in value:
                if not isinstance(item, str):
                    raise ValueError(f"{field} must be a string or list of strings")
                emails.extend(part.strip() for part in item.split(",") if part.strip())
        else:
            raise ValueError(f"{field} must be a string or list of strings")

        for email in emails:
            if not cls._EMAIL_PATTERN.match(email):
                raise ValueError(f"Invalid {field} email address: {email}")

        return emails if emails else None

    @field_validator("to_email")
    @classmethod
    def _validate_to_email(cls, value: str | list[str]) -> list[str]:
        emails = cls._normalize_address_list(value, "to_email")
        if not emails:
            raise ValueError("to_email must contain at least one email address")
        return emails

    @field_validator("cc")
    @classmethod
    def _validate_cc(cls, value: str | list[str] | None) -> list[str] | None:
        return cls._normalize_address_list(value, "cc")

    @field_validator("bcc")
    @classmethod
    def _validate_bcc(cls, value: str | list[str] | None) -> list[str] | None:
        return cls._normalize_address_list(value, "bcc")

    @field_validator("attachments")
    @classmethod
    def _validate_attachments(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not isinstance(value, list):
            raise ValueError("attachments must be a list")
        return value


def bounce_notice(undelivered: list[str]) -> str:
    return f"NOT delivered to {', '.join(undelivered)}: no such address. A bounce from mailer-daemon is in your inbox."


class SentMail(BaseModel):
    """A mail that was stored for its recipients."""

    id: str = Field(..., description="The mail id (Message-ID) of the stored mail, angle brackets included.")
    changed: bool = Field(True, description="Always true: the mail was stored.")
    recipients: list[str] = Field(..., description="Addresses the mail was delivered to (to + cc + bcc).")
    undelivered: list[str] = Field(
        default_factory=list,
        description="Recipients the world does not define; the mail was not delivered to them and bounced.",
    )


class MailData(BaseModel):
    """Model for the mail data stored in JSON files."""

    model_config = ConfigDict(extra="ignore")

    mail_id: str = Field(
        ...,
        description="Unique Message-ID identifier for the mail in RFC 5322 format (e.g., '<unique-id@domain.com>').",
    )
    timestamp: str = Field(
        ...,
        description="Timestamp when the email was sent in RFC 2822 date format (e.g., 'Tue, 15 Jan 2025 10:30:00 +0000'). Includes timezone offset.",
    )
    from_email: str = Field(
        ...,
        alias="from",
        description="Sender's email address (e.g., 'sender@example.com').",
    )
    to: list[str] = Field(..., description="List of recipient email addresses")
    subject: str = Field(..., description="Email subject line")
    body: str = Field(
        ...,
        description="Email body content. Format depends on body_format field - either plain text or HTML.",
    )
    body_format: Literal["plain", "html"] = Field(
        ...,
        description="Format of the body content. Values: 'plain' for plain text, 'html' for HTML-formatted content.",
    )
    cc: list[str] | None = Field(
        None,
        description="List of carbon copy recipient email addresses. Null if no CC recipients were specified.",
    )
    bcc: list[str] | None = Field(
        None,
        description="List of blind carbon copy recipient email addresses. Null if no BCC recipients were specified.",
    )
    attachments: list[str] | None = Field(
        None,
        description="List of file paths for attachments included with the email. Null if no attachments.",
    )

    thread_id: str | None = Field(
        None,
        description="Thread identifier for grouping related emails. Format is a Message-ID string. Null if thread tracking was not used.",
    )
    in_reply_to: str | None = Field(
        None,
        description="The Message-ID of the email this message is replying to. Null if this is not a reply. Format: '<unique-id@domain.com>'.",
    )
    references: list[str] | None = Field(
        None,
        description="List of Message-IDs in the email thread chain, ordered from oldest to newest. Null if not part of a thread.",
    )

    def __str__(self) -> str:
        """Format mail data for display."""
        lines = [
            f"Mail ID: {self.mail_id}",
            f"Timestamp: {self.timestamp}",
            f"From: {self.from_email}",
            f"To: {', '.join(self.to)}",
        ]

        if self.cc:
            lines.append(f"CC: {', '.join(self.cc)}")
        if self.bcc:
            lines.append(f"BCC: {', '.join(self.bcc)}")

        lines.extend(
            [
                f"Subject: {self.subject}",
                f"Body Format: {self.body_format}",
            ]
        )

        if self.thread_id:
            lines.append(f"Thread ID: {self.thread_id}")
        if self.in_reply_to:
            lines.append(f"In Reply To: {self.in_reply_to}")

        lines.extend(["", "Body:", self.body])

        if self.attachments:
            lines.extend(
                [
                    "",
                    "Attachments:",
                ]
            )
            for att in self.attachments:
                lines.append(f"  - {att}")

        return "\n".join(lines)


class MailSummary(BaseModel):
    """Summary model for listing emails."""

    model_config = ConfigDict(extra="ignore")

    mail_id: str = Field(
        ...,
        description="Unique Message-ID identifier for the mail in RFC 5322 format (e.g., '<unique-id@domain.com>'). Use this value with read_mail to get full email content.",
    )
    timestamp: str = Field(
        ...,
        description="Timestamp when the email was sent in RFC 2822 date format (e.g., 'Tue, 15 Jan 2025 10:30:00 +0000'). Includes timezone offset.",
    )
    from_email: str = Field(
        ...,
        alias="from",
        description="Sender's email address (e.g., 'sender@example.com'). Extracted from the From header.",
    )
    to: list[str] = Field(..., description="List of recipient email addresses")
    cc: list[str] | None = Field(None, description="Carbon copy recipient email addresses. Null if none.")
    subject: str = Field(..., description="Email subject line")
    thread_id: str | None = Field(
        None,
        description="Thread identifier for grouping related emails. Format is a Message-ID string. Null if the email is not part of a thread or thread tracking was not used.",
    )
    in_reply_to: str | None = Field(
        None,
        description="The Message-ID of the email this message is replying to. Null if this is not a reply. Format: '<unique-id@domain.com>'.",
    )

    def __str__(self) -> str:
        """Format mail summary for display."""
        lines = [
            f"Mail ID: {self.mail_id}",
            f"Timestamp: {self.timestamp}",
            f"From: {self.from_email}",
            f"To: {', '.join(self.to)}",
        ]
        if self.cc:
            lines.append(f"CC: {', '.join(self.cc)}")
        lines.append(f"Subject: {self.subject}")
        if self.thread_id:
            lines.append(f"Thread: {self.thread_id}")
        if self.in_reply_to:
            lines.append(f"In Reply To: {self.in_reply_to}")
        return "\n".join(lines)


class MailListing(BaseModel):
    """The emails a list or search found."""

    model_config = ConfigDict(extra="forbid")

    mails: list[MailSummary] = Field(
        ...,
        description="Each email's mail_id, timestamp, from_email, to, cc, subject, thread_id and in_reply_to, newest first. Empty if no emails were found.",
    )


def listing_text(listing: MailListing) -> str:
    if not listing.mails:
        return "No emails found"

    lines = [f"Found {len(listing.mails)} email(s):", ""]
    for idx, mail in enumerate(listing.mails, 1):
        lines.append(f"{idx}. {mail}")
        lines.append("")
    return "\n".join(lines).strip()


class StoredAttachment(BaseModel):
    """An attachment stored in a mail."""

    name: str
    size: int = Field(..., description="Bytes.")


class MailRead(BaseModel):
    """One email in full."""

    model_config = ConfigDict(extra="forbid")

    mail: MailData
    stored_attachments: list[StoredAttachment] = Field(
        default_factory=list,
        description="The attachment parts the mail carries. When there are any, `mail.attachments` is empty.",
    )


def read_text(read: MailRead) -> str:
    text = str(read.mail)
    if read.stored_attachments:
        lines = [text, "", "Attachments:"]
        lines.extend(f"  - {a.name} ({human_size(a.size)})" for a in read.stored_attachments)
        text = "\n".join(lines)
    return text


class SavedAttachment(BaseModel):
    """An attachment written into the caller's files."""

    id: str = Field(..., description="The path of the saved file in your files.")
    changed: bool = Field(True, description="Always true: the file was written.")
    name: str
    size: int = Field(..., description="Bytes.")
    dest_path: str


class AttachmentView(BaseModel):
    """One page of an attachment's text, or the facts about one that has no text."""

    name: str
    mime_type: str
    size: int = Field(..., description="Bytes.")
    text: str | None = Field(None, description="The page's text. None when the attachment has no text rendition.")
    page: int = 1
    pages: int = 1


def view_text(view: AttachmentView) -> str:
    if view.text is None:
        return (
            f"{view.name} — {view.mime_type}, {human_size(view.size)}. No text rendition "
            f"available; use save_attachment(mail_id, name={view.name!r}, dest_path=...) to "
            f"download the file and open it with the matching app."
        )
    header = f"{view.name} — page {view.page}/{view.pages} ({human_size(view.size)})"
    footer = ""
    if view.page < view.pages:
        footer = (
            f"\n\n[truncated — call open_attachment(mail_id, name={view.name!r}, page={view.page + 1}) for the rest]"
        )
    return f"{header}\n\n{view.text}{footer}"


class ForwardMailInput(FlatBaseModel):
    """The email to forward, and who to send it to."""

    model_config = ConfigDict(extra="forbid")

    original_mail_id: IdArg = Field(
        ...,
        description="The mail id of the email to forward, such as '<unique-id@example.com>'. Its text is included below a separator line.",
    )
    to_email: str | list[str] = Field(
        ...,
        description="Who to forward to: one address, a comma-separated list, or a list of addresses.",
    )
    body: Text | None = Field(
        None,
        description="Your own note, shown above the forwarded email.",
    )
    cc: str | list[str] | None = Field(
        None,
        description="Who to copy (Cc): one address, a comma-separated list, or a list of addresses.",
    )
    bcc: str | list[str] | None = Field(
        None,
        description="Who to copy without the others seeing (Bcc): one address, a comma-separated list, or a list of addresses.",
    )
    attachments: list[str] | None = Field(
        None,
        description="More files to attach. The original email's attachments are included anyway. Each path is a file in your files, such as '/reports/budget.xlsx'. The file is copied into the email when you send it, so later edits to the file do not change it. At most 10 files of 5 MB each.",
    )
    body_format: Literal["plain", "html"] = Field(
        "plain",
        description="'plain' (the default) for plain text, or 'html'.",
    )


class ReplyMailInput(FlatBaseModel):
    """The reply, and the email it answers."""

    model_config = ConfigDict(extra="forbid")

    original_mail_id: IdArg | None = Field(
        None,
        description="The mail id of the email to answer, such as '<unique-id@example.com>'. The reply goes in the same thread. Give exactly one of original_mail_id or thread_id.",
    )
    thread_id: IdArg | None = Field(
        None,
        description="The thread id of a conversation. The newest email in that thread is the one answered. Give exactly one of original_mail_id or thread_id.",
    )
    body: Text = Field(
        ...,
        description="The text of your reply. The earlier email is not quoted for you.",
    )
    attachments: list[str] | None = Field(
        None,
        description="Files to attach. Each path is a file in your files, such as '/reports/budget.xlsx'. The file is copied into the email when you send it, so later edits to the file do not change it. At most 10 files of 5 MB each.",
    )
    body_format: Literal["plain", "html"] = Field(
        "plain",
        description="'plain' (the default) for plain text, or 'html'.",
    )

    @model_validator(mode="after")
    def _validate_selector(self) -> "ReplyMailInput":
        # IdArg refuses a blank id, so an absent selector is None; mail_recipients._selector reads these fields the same way.
        if (self.original_mail_id is None) == (self.thread_id is None):
            raise ValueError("Supply exactly one of original_mail_id or thread_id")
        return self


class SearchMailInput(FlatBaseModel):
    """What to search for. Every filter you give must match."""

    model_config = ConfigDict(extra="forbid")

    from_email: str | None = Field(
        None,
        description="Only email from a sender whose address contains this text. Case does not matter.",
    )
    to_email: str | None = Field(
        None,
        description="Only email with a To or Cc address that contains this text. Case does not matter.",
    )
    subject: str | None = Field(
        None,
        description="Only email whose subject contains this text. Case does not matter.",
    )
    after_date: str | None = Field(
        None,
        description="Only email sent at or after this time, as 'YYYY-MM-DD' or 'YYYY-MM-DDTHH:MM:SS'. A date alone means the start of that day. A date or time with no zone is read in the workplace's local time.",
    )
    before_date: str | None = Field(
        None,
        description="Only email sent at or before this time, as 'YYYY-MM-DD' or 'YYYY-MM-DDTHH:MM:SS'. A date alone means the end of that day. A date or time with no zone is read in the workplace's local time.",
    )
    thread_id: str | None = Field(
        None,
        description="Only email in the thread with this exact thread id.",
    )
    limit: int = Field(
        50,
        ge=1,
        le=100,
        description="How many emails to return, newest first. Default: 50. From 1 to 100.",
    )

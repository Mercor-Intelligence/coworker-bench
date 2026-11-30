"""Attachments frozen into MIME parts at send time.

send, reply and forward copy a file's bytes into the message, so later edits to the file do not
change what was sent. save_attachment writes the stored bytes back out; open_attachment reads them
as paged text.

Files are read and written only through the caller's own mounts, resolved with the coordinator-stamped
``caller_actor_id``. ``from_email`` is agent-controlled and never used for this. A path outside the
caller's mounts reads as not found.
"""

import mimetypes
import os

from mcp_tenancy import tenancy as _fs
from utils.config import MAX_ATTACHMENT_BYTES, MAX_ATTACHMENT_COUNT
from utils.identity import acting_actor_id
from world_contract.office_preview import office_text_from_bytes


class AttachmentError(Exception):
    """An attachment could not be snapshotted or saved."""


def _as_actor():
    """Scope path resolution to the caller's mounts; with no caller the target agent's mounts apply."""
    return _fs.acting_as(acting_actor_id())


def _guess_mime(filename: str) -> tuple[str, str]:
    guessed, _ = mimetypes.guess_type(filename)
    if not guessed or "/" not in guessed:
        return "application", "octet-stream"
    maintype, subtype = guessed.split("/", 1)
    return maintype, subtype


def resolve_readable(path: str) -> str:
    """Physical path of a readable file in the caller's mounts, else ``AttachmentError``."""
    with _as_actor():
        try:
            return _fs.resolve_virtual_path(path, check_exists=True, must_be_file=True)
        except Exception as e:  # FileNotFoundError / traversal / containment
            raise AttachmentError(f"attachment not found or not accessible: {path}") from e


def resolve_writable_dest(dest_path: str) -> str:
    """Physical path to write to in the caller's mounts; the leaf need not exist."""
    with _as_actor():
        try:
            return _fs.resolve_virtual_path(dest_path, check_exists=False)
        except Exception as e:
            raise AttachmentError(f"destination not accessible: {dest_path}") from e


def write_saved(phys: str, data: bytes) -> None:
    """Write `data` to a path ``resolve_writable_dest`` returned, creating its folders.

    A symlink leading out of the caller's mounts, even one planted after the path was checked, raises ``AttachmentError``.
    """
    with _as_actor():
        try:
            fd = _fs.open_in_root(phys, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o666, make_parents=True)
        except _fs.ActorPathError as e:
            raise AttachmentError("destination not accessible") from e
    with open(fd, "wb") as f:
        f.write(data)


def attachment_text(name: str, data: bytes, maintype: str, subtype: str) -> str | None:
    """Extracted text of an Office or text attachment, or None for any other kind."""
    office = office_text_from_bytes(name, data)
    if office is not None:
        return office
    if maintype == "text":
        return data.decode("utf-8", errors="replace")
    return None


def paginate_text(text: str, page: int, page_chars: int) -> tuple[str, int] | None:
    """``(chunk, total_pages)`` for a 1-based ``page``, or None when it is out of range."""
    total = max(1, (len(text) + page_chars - 1) // page_chars)
    if page < 1 or page > total:
        return None
    start = (page - 1) * page_chars
    return text[start : start + page_chars], total


def snapshot_attachments(paths: list[str] | None) -> list[tuple[str, bytes, str, str]]:
    """Snapshot each path to ``(filename, data, maintype, subtype)`` within the count and size caps.

    Raises ``AttachmentError`` on the first path that fails."""
    paths = paths or []
    if len(paths) > MAX_ATTACHMENT_COUNT:
        raise AttachmentError(f"too many attachments: {len(paths)} (max {MAX_ATTACHMENT_COUNT})")
    out: list[tuple[str, bytes, str, str]] = []
    for p in paths:
        phys = resolve_readable(p)
        try:
            with _as_actor():
                fd = _fs.open_in_root(phys)
        except (OSError, _fs.ActorPathError) as e:
            raise AttachmentError(f"attachment not readable: {p}") from e
        with open(fd, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            if size > MAX_ATTACHMENT_BYTES:
                raise AttachmentError(f"attachment too large: {p} ({size} bytes, max {MAX_ATTACHMENT_BYTES})")
            data = f.read()
        filename = os.path.basename(p.rstrip("/")) or "attachment"
        maintype, subtype = _guess_mime(filename)
        out.append((filename, data, maintype, subtype))
    return out


def add_attachments_to_message(msg, snapshots: list[tuple[str, bytes, str, str]]) -> None:
    for filename, data, maintype, subtype in snapshots:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)


def human_size(nbytes: int) -> str:
    if nbytes < 1024:
        return f"{nbytes} B"
    for unit in ("KB", "MB", "GB"):
        nbytes /= 1024.0
        if nbytes < 1024 or unit == "GB":
            return f"{nbytes:.1f} {unit}".replace(".0 ", " ")
    return f"{nbytes:.1f} GB"


def _norm_name(name: str) -> str:
    """The name without a trailing size hint copied from a listing (``Nike.xlsx (34 KB)``)."""
    name = (name or "").strip()
    if name.endswith(")") and " (" in name:
        name = name[: name.rfind(" (")].strip()
    return name


def find_stored_attachment(message, name: str) -> tuple[str, bytes, str, str] | None:
    """The first stored attachment of ``message`` named ``name``, or None."""
    want = _norm_name(name)
    for part in iter_stored_attachments(message):
        if part[0] == want:
            return part
    return None


def iter_stored_attachments(message) -> list[tuple[str, bytes, str, str]]:
    """The message's attachment parts as ``(filename, data, maintype, subtype)``; empty for a seed with none."""
    if not message.is_multipart():
        return []
    out: list[tuple[str, bytes, str, str]] = []
    for part in message.walk():
        if part.get_content_disposition() != "attachment":
            continue
        filename = part.get_filename() or "attachment"
        payload = part.get_payload(decode=True)
        data = payload if isinstance(payload, bytes) else b""
        out.append((filename, data, part.get_content_maintype(), part.get_content_subtype()))
    return out

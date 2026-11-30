import mimetypes
import os
import stat
from typing import Annotated

from app_kit.tool import kit_tool
from models.files import FolderEntry, FolderListing, folder_listing_text
from pydantic import Field
from utils.path_utils import PathTraversalError
from utils.path_utils import open_in_root as _open_in_root
from utils.path_utils import resolve_under_root as _resolve_under_root
from utils.path_utils import stat_in_root as _stat_in_root
from utils.refusals import path_refusal


def _entry_stat(base: str, entry: os.DirEntry) -> os.stat_result | None:
    """The entry's stat, or None to leave it out. A symlink is followed only within the caller's files, so a link out shows neither kind nor size."""
    try:
        if not entry.is_symlink():
            return entry.stat(follow_symlinks=False)
        return _stat_in_root(os.path.join(base, entry.name))
    except (OSError, PathTraversalError):
        return None


@kit_tool(data=FolderListing, render=folder_listing_text)
def list_files(
    path: Annotated[
        str,
        Field(
            description="The folder to list, starting with '/' (for example, '/documents'). Default: '/', the top of your files. Returns one line per entry: \"'name' (folder)\" for a folder, \"'name' (mime/type file) N bytes\" for a file. The MIME type comes from the file name, or 'unknown'. A path that is missing, outside your files or not the right kind is refused. An empty folder returns a line saying so."
        ),
    ] = "/",
) -> FolderListing:
    """List the files and folders directly inside a folder, with each file's type and size."""
    try:
        base = _resolve_under_root(path)
    except PathTraversalError:
        raise path_refusal("access denied", path) from None

    if not os.path.exists(base):
        raise path_refusal("not found", path)
    if not os.path.isdir(base):
        raise path_refusal("not a directory", path)

    entries: list[FolderEntry] = []
    folder: int | None = None
    try:
        # Listed through a descriptor opened inside the caller's files, so a folder swapped for a symlink after the check is refused.
        folder = _open_in_root(base, os.O_RDONLY | os.O_DIRECTORY)
        with os.scandir(folder) as scanned:
            for entry in scanned:
                info = _entry_stat(base, entry)
                if info is None:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    entries.append(FolderEntry(name=entry.name, kind="folder"))
                elif stat.S_ISREG(info.st_mode):
                    mimetype, _ = mimetypes.guess_type(entry.name)
                    entries.append(FolderEntry(name=entry.name, kind="file", mime_type=mimetype, size=info.st_size))
    except FileNotFoundError:
        raise path_refusal("not found", path) from None
    except PermissionError:
        raise path_refusal("permission denied", path) from None
    except NotADirectoryError:
        raise path_refusal("not a directory", path) from None
    except PathTraversalError:
        raise path_refusal("access denied", path) from None
    finally:
        if folder is not None:
            os.close(folder)

    return FolderListing(path=path, entries=entries)

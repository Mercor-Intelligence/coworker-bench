"""What each filesystem tool answers, and the text that answer is shown as."""

from typing import Literal

from pydantic import BaseModel


class FolderEntry(BaseModel):
    name: str
    kind: Literal["folder", "file"]
    mime_type: str | None = None
    size: int | None = None


class FolderListing(BaseModel):
    path: str
    entries: list[FolderEntry]


def folder_listing_text(listing: FolderListing) -> str:
    if listing.entries:
        return "".join(
            f"'{e.name}' (folder)\n"
            if e.kind == "folder"
            else f"'{e.name}' ({e.mime_type or 'unknown'} file) {e.size} bytes\n"
            for e in listing.entries
        )
    if not listing.path or listing.path == "/":
        return (
            "Directory is empty. If you expected files here, use a more specific "
            "path (e.g., '/documents', '/data'). The root '/' maps to the sandbox "
            "root which may not contain files at the top level."
        )
    return f"No items found in '{listing.path}'"


class TextFile(BaseModel):
    text: str
    truncated: bool = False


class ImageFile(BaseModel):
    """An image file. The image itself comes with the answer, as an image block."""

    path: str
    format: str
    size: int


class FileSearch(BaseModel):
    pattern: str
    path: str
    matches: list[str]
    limited_to: int | None = None


def file_search_text(search: FileSearch) -> str:
    if not search.matches:
        if search.path == "/":
            return (
                f"No files matching '{search.pattern}' found in {search.path}. "
                "The sandbox root may not contain files at the top level. "
                "Try searching in a subdirectory (e.g., '/documents', '/data')."
            )
        return f"No files matching '{search.pattern}' found in {search.path}"
    result = f"Found {len(search.matches)} file(s) matching '{search.pattern}':\n" + "\n".join(search.matches)
    if search.limited_to is not None:
        result += f"\n\n(Results limited to {search.limited_to})"
    return result


class FileDetails(BaseModel):
    text: str


class DirectoryTree(BaseModel):
    text: str


def text_of(answer: TextFile | FileDetails | DirectoryTree) -> str:
    return answer.text

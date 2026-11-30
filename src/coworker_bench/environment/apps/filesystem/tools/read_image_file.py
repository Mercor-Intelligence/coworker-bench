import os
from typing import Annotated

from app_kit.tool import Picture, Refusal, kit_tool
from models.files import ImageFile
from pydantic import Field
from utils.path_utils import (
    PathTraversalError,
)
from utils.path_utils import (
    open_in_root as _open_in_root,
)
from utils.path_utils import (
    resolve_under_root as _resolve_under_root,
)
from utils.path_utils import (
    validate_real_path as _validate_real_path,
)


def _detect_image_format(data: bytes, fallback: str) -> str:
    """The image format from magic bytes, else `fallback`.

    An extension can lie (a JPEG saved as .png), and vision APIs reject a media type that does not match the bytes.
    """
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return fallback


@kit_tool(data=ImageFile)
def read_image_file(
    file_path: Annotated[
        str,
        Field(
            description="The image file, starting with '/' (for example, '/images/screenshot.png'). It must end in .png, .jpg, .jpeg, .gif or .webp, in any case. A missing file, another file type or a folder returns an error."
        ),
    ],
) -> Picture[ImageFile]:
    """Open an image file so you can look at it."""
    if not isinstance(file_path, str) or not file_path:
        raise Refusal("invalid_input", "File path is required", field="file_path")

    if not file_path.startswith("/"):
        raise Refusal("invalid_input", "File path must start with /", field="file_path")

    file_ext = file_path.lower().split(".")[-1]
    if file_ext not in ("png", "jpg", "jpeg", "gif", "webp"):
        raise Refusal(
            "invalid_input",
            f"Unsupported image format: {file_ext}. Supported formats: png, jpg, jpeg, gif, webp",
            field="file_path",
        )

    try:
        target_path = _resolve_under_root(file_path)
    except PathTraversalError as exc:
        raise Refusal("forbidden", f"Access denied: {file_path}") from exc

    # lexists, so a symlink is not followed before the real-path check.
    if not os.path.lexists(target_path):
        raise Refusal("not_found", f"File not found: {file_path}", field="file_path")

    # Check the real path is inside the sandbox before touching the file.
    real_path = _validate_real_path(target_path)

    if not os.path.isfile(real_path):
        raise Refusal("invalid_input", f"Not a file: {file_path}", field="file_path")

    try:
        fd = _open_in_root(real_path)
    except PathTraversalError as exc:
        raise Refusal("forbidden", f"Access denied: {file_path}") from exc
    with open(fd, "rb") as f:
        image_data = f.read()

    ext_format = {
        "png": "png",
        "jpg": "jpeg",
        "jpeg": "jpeg",
        "gif": "gif",
        "webp": "webp",
    }[file_ext]
    image_format = _detect_image_format(image_data, ext_format)
    return Picture(
        ImageFile(path=file_path, format=image_format, size=len(image_data)), image_data, f"image/{image_format}"
    )

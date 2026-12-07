import os
from typing import Annotated

from app_kit.tool import Refusal, kit_tool
from loguru import logger
from models.files import TextFile, text_of
from pydantic import Field
from tools.text_file_types import (
    MAX_TEXT_CHARS,
    TEXT_EXTENSIONS,
)
from tools.text_file_types import (
    cut_text as _cut_text,
)
from tools.text_file_types import (
    get_extension as _get_extension,
)
from tools.text_file_types import (
    unsupported_type_message as _unsupported_type_message,
)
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
    stat_in_root as _stat_in_root,
)
from utils.path_utils import (
    validate_real_path as _validate_real_path,
)

LARGE_FILE_WARNING_BYTES = 3 * 1024 * 1024 * 1024


@kit_tool(data=TextFile, render=text_of)
def read_text_file(
    file_path: Annotated[
        str,
        Field(
            description="The text file, starting with '/' (for example, '/config/settings.json'). These extensions can be read: txt, json, csv, py, md, xml, yaml, yml, js, ts, jsx, tsx, htm, html, css, scss, less, java, c, cpp, h, hpp, rs, go, rb, php, sh, bash, zsh, fish, ps1, bat, cmd, sql, graphql, gql, toml, ini, cfg, conf, env, properties, log, gitignore, dockerignore, editorconfig, rst, tex, bib, eml. So can files named Makefile, Dockerfile or Vagrantfile. Returns the file as text, up to 100,000 characters; a longer file is cut and says so. A missing file, another file type or text that does not decode returns an error."
        ),
    ],
    encoding: Annotated[
        str,
        Field(
            description="The text encoding to read with. Default: 'utf-8'. Others include 'latin-1', 'ascii', 'utf-16' and 'cp1252'. A file that does not decode returns an error."
        ),
    ] = "utf-8",
    max_size: Annotated[
        int,
        Field(description="Ignored. At most 100,000 characters are returned."),
    ] = 0,
) -> TextFile:
    """Read a text file, up to 100,000 characters. Only text file types can be read, such as .txt, .json, .csv, .py, .md, .xml, .yaml, .html and .sh. Spreadsheets have their own tools; read other files, such as PDFs and Word files, with the code tool (Python there has pypdf and python-docx)."""
    if not isinstance(file_path, str) or not file_path:
        raise Refusal("invalid_input", "File path is required", field="file_path")

    if not file_path.startswith("/"):
        raise Refusal("invalid_input", "File path must start with /", field="file_path")

    file_ext = _get_extension(file_path)
    if file_ext not in TEXT_EXTENSIONS:
        raise Refusal("invalid_input", _unsupported_type_message(file_ext), field="file_path")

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
        file_size = _stat_in_root(real_path).st_size
    except PathTraversalError as exc:
        raise Refusal("forbidden", f"Access denied: {file_path}") from exc
    if file_size > LARGE_FILE_WARNING_BYTES:
        size_gb = file_size / (1024 * 1024 * 1024)
        logger.warning(
            f"Processing large file: {file_path} ({size_gb:.2f}GB). This may take longer and use significant memory."
        )

    try:
        fd = _open_in_root(real_path)
    except PathTraversalError as exc:
        raise Refusal("forbidden", f"Access denied: {file_path}") from exc
    try:
        with open(fd, encoding=encoding) as f:
            # One character past the limit tells whether the file goes on.
            raw = f.read(MAX_TEXT_CHARS + 1)
            return TextFile(text=_cut_text(raw, file_size), truncated=len(raw) > MAX_TEXT_CHARS)
    except UnicodeDecodeError as exc:
        raise Refusal("invalid_input", f"Failed to decode file with encoding '{encoding}': {exc}") from exc
    except LookupError as exc:
        raise Refusal("invalid_input", f"Unknown encoding: {encoding}", field="encoding") from exc

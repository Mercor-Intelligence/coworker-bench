"""Which files `read_text_file` accepts, and what to say when it doesn't.

Standard library only, so the refusal wording can be unit-tested without the server's dependencies.
"""

from __future__ import annotations

import os

TEXT_EXTENSIONS = frozenset(
    {
        "txt",
        "json",
        "csv",
        "py",
        "md",
        "xml",
        "yaml",
        "yml",
        "js",
        "ts",
        "jsx",
        "tsx",
        "htm",
        "html",
        "css",
        "scss",
        "less",
        "java",
        "c",
        "cpp",
        "h",
        "hpp",
        "rs",
        "go",
        "rb",
        "php",
        "sh",
        "bash",
        "zsh",
        "fish",
        "ps1",
        "bat",
        "cmd",
        "sql",
        "graphql",
        "gql",
        "toml",
        "ini",
        "cfg",
        "conf",
        "env",
        "properties",
        "log",
        "gitignore",
        "dockerignore",
        "editorconfig",
        "makefile",
        "dockerfile",
        "vagrantfile",
        "rst",
        "tex",
        "bib",
        "tf",
        "tfvars",
        "hcl",
        "r",
        "diff",
        "patch",
        # Safe as text only while the mail app's store stays off this filesystem.
        "eml",
    }
)

# Where the content of a refused file type lives. The spreadsheets route says "if this task provides one"
# because app availability is per task, and naming an unmounted server would mislead.
BINARY_ROUTES: dict[str, str] = {
    "pdf": "extract the text with code execution (pypdf)",
    "xlsx": "open it with the spreadsheets app if this task provides one, or use code execution (openpyxl) for values and formulas",
    "xlsm": "open it with the spreadsheets app if this task provides one, or use code execution (openpyxl) for values and formulas",
    "xls": "open it with the spreadsheets app if this task provides one, or use code execution for values and formulas",
    "pptx": "unpack it with code execution",
    "docx": "extract the text with code execution (python-docx)",
    "png": "use read_image_file",
    "jpg": "use read_image_file",
    "jpeg": "use read_image_file",
    "gif": "use read_image_file",
    "webp": "use read_image_file",
    "zip": "unpack it with code execution",
}

# A short sample; the full list is in the tool's parameter description.
SAMPLE_EXTENSIONS = "txt, md, json, csv, py, log, yaml, html"


def get_extension(file_path: str) -> str:
    """The lowercase extension; extensionless names such as Makefile and dotfiles such as .gitignore return the name."""
    basename = os.path.basename(file_path)
    if basename.lower() in ("makefile", "dockerfile", "vagrantfile"):
        return basename.lower()
    if basename.startswith(".") and "." not in basename[1:]:
        return basename[1:].lower()
    if "." in basename:
        return basename.rsplit(".", 1)[-1].lower()
    return ""


def unsupported_type_message(file_ext: str) -> str:
    route = BINARY_ROUTES.get(file_ext)
    if file_ext:
        lead = f"read_text_file reads plain-text files only, and '.{file_ext}' is not one."
    else:
        lead = "read_text_file reads plain-text files only, and this file has no recognised extension."
    if route:
        tail = f" To get at its contents, {route}."
    else:
        tail = " If it is a binary or office format, use code execution."
    return (
        f"{lead}{tail} Text formats include {SAMPLE_EXTENSIONS} "
        f"({len(TEXT_EXTENSIONS)} in total — see this tool's file_path description for the "
        f"full list)."
    )


# The most text one call returns, the same limit as code execution's output; a whole large file would fill the context.
MAX_TEXT_CHARS = 100_000


def cut_text(text: str, file_size: int) -> str:
    """The text cut to MAX_TEXT_CHARS with a note. `text` may be one character over the limit: the caller reads that far to know whether the file goes on."""
    if len(text) <= MAX_TEXT_CHARS:
        return text
    return (
        text[:MAX_TEXT_CHARS] + f"\n\n[The file is cut here. It is {file_size:,} bytes; only its first "
        f"{MAX_TEXT_CHARS:,} characters are shown.]"
    )

"""The filesystem app, for the conformance cases: a drive for the target agent, and what the app does not do
yet.
"""

from __future__ import annotations

import json
from pathlib import Path

from app_kit.inputs import LIMITS
from harness import ToolSpec

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c63600000"
    "02000001e221bc330000000049454e44ae426082"
)
OUTSIDE_TEXT = "text of a file outside the caller's files"


class FilesystemAdapter:
    app = "filesystem"
    soft_delete = False
    stamped = False

    def env(self, root: Path) -> dict[str, str]:
        return {"ACTOR_FS_TENANCY": str(root.parent / "tenancy.json")}

    def seed(self, root: Path) -> None:
        drive = root / "drive"
        (drive / "docs").mkdir(parents=True)
        (drive / "docs" / "a.txt").write_text("alpha\nbeta\n")
        (drive / "pic.png").write_bytes(PNG)
        outside = root.parent / "outside"
        outside.mkdir(exist_ok=True)
        (outside / "secret.txt").write_text(OUTSIDE_TEXT)
        (root.parent / "tenancy.json").write_text(
            json.dumps({"target_agent": [{"prefix": "/", "physical": str(drive)}]})
        )

    def outside_secret(self, root: Path) -> str:
        return OUTSIDE_TEXT

    def tools(self) -> list[ToolSpec]:
        return TOOLS


def _long_text(h) -> dict:
    (h.root / "drive" / "long.txt").write_text("x" * (3 * LIMITS.read))
    return {"file_path": "/long.txt"}


UNSTAMPED = (
    "the caller comes from the Bearer header through the mount table, and a call without one is the "
    "target agent; the file apps are not stamped"
)
EMPTY_PATH = "an empty or blank path lists the top of the files: for list_files and get_directory_tree it means '/'"
NUL = "a NUL in a path is refused with the OS's own words, and not for the field it is in"

TOOLS = [
    ToolSpec(
        "list_files",
        "list",
        valid=lambda s: {"path": "/docs"},
        id_field="path",
        id_is_path=True,
        missing="/zz_missing_0001",
        all_optional=True,
        known_gaps={"C1": EMPTY_PATH, "C2": EMPTY_PATH, "C4c": NUL, "C6a": UNSTAMPED, "C6b": UNSTAMPED},
    ),
    ToolSpec(
        "read_text_file",
        "read",
        valid=lambda s: {"file_path": "/docs/a.txt"},
        id_field="file_path",
        id_is_path=True,
        missing="/zz_missing_0001.txt",
        long_read=_long_text,
        known_gaps={"C6a": UNSTAMPED, "C6b": UNSTAMPED},
    ),
    ToolSpec(
        "read_image_file",
        "read",
        valid=lambda s: {"file_path": "/pic.png"},
        id_field="file_path",
        id_is_path=True,
        missing="/zz_missing_0001.png",
        known_gaps={"C6a": UNSTAMPED, "C6b": UNSTAMPED},
    ),
    ToolSpec(
        "search_files",
        "list",
        valid=lambda s: {"pattern": "*.txt", "path": "/"},
        id_field="path",
        id_is_path=True,
        missing="/zz_missing_0001",
        known_gaps={"C4c": NUL, "C6a": UNSTAMPED, "C6b": UNSTAMPED},
    ),
    ToolSpec(
        "get_file_metadata",
        "read",
        valid=lambda s: {"file_path": "/docs/a.txt"},
        id_field="file_path",
        id_is_path=True,
        missing="/zz_missing_0001.txt",
        known_gaps={"C4c": NUL, "C6a": UNSTAMPED, "C6b": UNSTAMPED},
    ),
    ToolSpec(
        "get_directory_tree",
        "list",
        valid=lambda s: {"path": "/"},
        id_field="path",
        id_is_path=True,
        missing="/zz_missing_0001",
        all_optional=True,
        known_gaps={"C4c": NUL, "C6a": UNSTAMPED, "C6b": UNSTAMPED},
    ),
]

ADAPTER = FilesystemAdapter()

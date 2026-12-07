"""The code app, for the conformance cases: one tool that runs a shell command, and what it does not do yet."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from app_kit.inputs import LIMITS
from harness import ToolSpec

CODE = Path(__file__).resolve().parents[4] / "src" / "coworker_bench" / "environment" / "apps" / "code"


def _library(work: Path) -> str:
    if shutil.which("gcc") is None:
        return "/app/lib/sandbox_fs.so"
    built = work / "sandbox_fs.so"
    subprocess.run(
        ["gcc", "-shared", "-fPIC", "-O2", "-o", str(built), str(CODE / "sandbox_fs.c"), "-ldl", "-lpthread"],
        check=True,
    )
    built.chmod(0o755)
    return str(built)


class CodeAdapter:
    app = "code"
    soft_delete = False
    stamped = True

    def env(self, root: Path) -> dict[str, str]:
        return {
            "APP_FS_ROOT": str(root / "drive"),
            "CODE_EXEC_COMMAND_TIMEOUT": "10",
            "SANDBOX_LIBRARY_PATH": _library(root.parent),
        }

    def seed(self, root: Path) -> None:
        # Where the world runs as root, a command runs as another user, which must be able to reach the drive.
        for folder in (root.parent, root):
            folder.chmod(0o755)
        (root / "drive").mkdir()
        (root / "drive" / "notes.txt").write_text("alpha\n")
        os.environ.pop("CODE_EXEC_ALLOWED_ACTORS", None)

    def stored_text(self, root: Path, space: str) -> str:
        """Everything in the drive: the command's only lasting effect."""
        return "".join(
            p.read_text(encoding="utf-8", errors="replace") for p in sorted((root / "drive").rglob("*")) if p.is_file()
        )

    def break_writes(self, monkeypatch) -> None:
        import tools.code_exec

        def failing(*args, **kwargs):
            raise RuntimeError("the sandbox broke")

        monkeypatch.setattr(tools.code_exec, "run_sandboxed_command", failing)

    def tools(self) -> list[ToolSpec]:
        return TOOLS


def _long_output(h) -> dict:
    return {"request": {"code": f"head -c {3 * LIMITS.read} /dev/zero | tr '\\0' x"}}


EMPTY = (
    "an empty or blank command is run (bash accepts it) and answers its empty output; "
    "an empty command is valid shell, so it is not refused"
)
NOT_IN_CAST = (
    "the app has no cast to check a caller against: a stamp from outside the cast is refused by the "
    "code gate as forbidden, not as no_caller"
)
NO_ITEM = (
    "a command makes no item: its answer is the run (exit code, output, timed out, truncated), "
    "with no id and no `changed`"
)

TOOLS = [
    ToolSpec(
        "code_exec",
        "act",
        valid=lambda s: {"request": {"code": "echo hello"}},
        nonblank_fields=["request.code"],
        long_read=_long_output,
        known_gaps={"C1": EMPTY, "C2": EMPTY, "C16": EMPTY, "C6b": NOT_IN_CAST, "C11b": NO_ITEM},
    ),
]

ADAPTER = CodeAdapter()

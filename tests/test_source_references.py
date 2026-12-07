"""Every repo path a comment or docstring names exists, so a reader who follows one finds something."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PACKAGE = REPO / "src" / "coworker_bench"
SCANNED = [REPO / "src"]  # the apps live under src/coworker_bench/environment/
# Not scanned: grader/. The judge reads its instruction files, so editing them can change a grade.
# The package's own README names the package's files (`tests/test.sh`), not this repo's.
SKIPPED = [PACKAGE / "grader", PACKAGE / "harbor" / "templates" / "README.md"]

FOLDERS = (
    "src",
    "apps",
    "tests",
    "docker",
    "runtimes",
    "docs",
    "design",
    "cli",
    "compiler",
    "grader",
    "harbor",
    "task",
    "grade",
    "compile",
    "cliapp",
)
# a folder, any sub-folders, then a file name with an extension (and an optional `.symbol`)
REFERENCE = re.compile(r"(?<![\w/.<{$-])((?:" + "|".join(FOLDERS) + r")/(?:[\w-]+/)*[\w-]+\.[\w.]*\w)(?![\w/<*{])")
ROOTS = (REPO, PACKAGE, REPO / "src" / "coworker_bench" / "environment")


def _exists(ref: str) -> bool:
    ref = ref.split("::")[0]
    candidates = {ref}
    # `compiler/fs_tenancy.build_fs_tenancy` names a symbol inside compiler/fs_tenancy.py
    head, _, _ = ref.rpartition(".")
    if head:
        candidates |= {head, head + ".py"}
    return any((root / c).is_file() for root in ROOTS for c in candidates)


def _sources():
    for top in SCANNED:
        for path in sorted(top.rglob("*")):
            if path.suffix not in (".py", ".md") or {".venv", "node_modules"} & set(path.parts):
                continue
            if any(path.is_relative_to(skip) for skip in SKIPPED):
                continue
            yield path


def test_every_repo_path_named_in_src_and_apps_exists():
    """Every repo path a comment or docstring names exists, so no comment points at a file or design doc that
    is not in the repo.
    """
    missing = [
        f"{path.relative_to(REPO)}:{n}: {m.group(1)}"
        for path in _sources()
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
        for m in REFERENCE.finditer(line)
        if not _exists(m.group(1))
    ]
    assert missing == [], "\n".join(missing)


def test_a_folder_does_not_stand_in_for_a_file():
    """A file path is found only when that file exists: `environment/gateway.py` is missing even though the
    folder `environment/gateway/` exists.
    """
    assert (PACKAGE / "environment" / "gateway").is_dir()
    assert not _exists("environment/gateway.py")
    assert _exists("environment/gateway/__init__.py")

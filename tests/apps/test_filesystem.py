"""Filesystem: answers to a bad path match the other file apps."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

pytest.importorskip("loguru")
APP = Path(__file__).resolve().parents[2] / "src" / "coworker_bench" / "environment" / "apps" / "filesystem"
sys.path.insert(0, str(APP))
ROOT = Path(tempfile.mkdtemp(prefix="filesystem-test-"))
os.environ["ACTOR_FS_TENANCY"] = str(ROOT / "fs_tenancy.json")

from mcp_tenancy.tenancy import actor_paths


@pytest.fixture
def drive(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    (ROOT / "fs_tenancy.json").write_text(json.dumps({"target_agent": [{"prefix": "/", "physical": str(shared)}]}))
    return shared


class Refused(Exception):
    """A tool refused the call: `code`, and the message as the exception's text."""

    def __init__(self, error: dict) -> None:
        super().__init__(error["message"])
        self.code = error["code"]


def run(actor: str, tool, *args):
    """Call a tool as `actor`: its answer's text, or `Refused` for a refusal."""

    async def go():
        actor_paths.set_current_actor_id(actor)
        return await tool(*args)

    result = asyncio.run(go())
    if not hasattr(result, "is_error"):  # a helper, not a tool
        return result
    if result.is_error:
        raise Refused(result.structured_content["error"])
    return result.content[0].text


def test_an_empty_path_says_the_path_is_required(drive):
    from tools.get_file_metadata import get_file_metadata
    from tools.read_image_file import read_image_file
    from tools.read_text_file import read_text_file

    for tool in (read_text_file, read_image_file, get_file_metadata):
        with pytest.raises(Refused, match=r"^File path is required$"):
            run("target_agent", tool, "")


def test_a_missing_mount_table_fails_loudly(drive, monkeypatch):
    import mcp_tenancy
    from tools.read_text_file import read_text_file

    monkeypatch.delenv("ACTOR_FS_TENANCY")
    with pytest.raises(mcp_tenancy.TenancyConfigError, match="ACTOR_FS_TENANCY is not set"):
        mcp_tenancy.require_table()
    # A read still fails; the caller is told only that the tool failed, and the cause is logged.
    with pytest.raises(Refused, match=r"^The tool failed \(TenancyConfigError\)\.$"):
        run("target_agent", read_text_file, "/a.txt")

    monkeypatch.setenv("ACTOR_FS_TENANCY", str(ROOT / "absent.json"))
    with pytest.raises(mcp_tenancy.TenancyConfigError, match="cannot be read"):
        mcp_tenancy.require_table()


def test_a_malformed_mount_table_fails_loudly(drive, monkeypatch):
    import mcp_tenancy

    table = ROOT / "bad.json"
    monkeypatch.setenv("ACTOR_FS_TENANCY", str(table))
    table.write_text("{not json")
    with pytest.raises(mcp_tenancy.TenancyConfigError, match="not valid JSON"):
        mcp_tenancy.require_table()
    table.write_text(json.dumps({"target_agent": [{"prefix": "/"}]}))
    with pytest.raises(mcp_tenancy.TenancyConfigError, match="without prefix and physical"):
        mcp_tenancy.require_table()


def test_an_actor_missing_from_the_table_has_no_files(drive):
    from tools.read_text_file import read_text_file

    (drive / "a.txt").write_text("x")
    with pytest.raises(Exception, match="does not exist"):
        run("dana_vca", read_text_file, "/a.txt")


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("list_files", ("/",)),
        ("search_files", ("*", "/")),
        ("get_directory_tree", ("/",)),
        ("get_file_metadata", ("/a.txt",)),
    ],
)
def test_an_actor_with_no_files_fails_the_call_on_every_tool(drive, tool, arguments):
    """A path under none of the caller's mounts fails the call; it is not answered as text."""
    import importlib

    fn = getattr(importlib.import_module(f"tools.{tool}"), tool)
    (drive / "a.txt").write_text("x")
    with pytest.raises(Exception, match="does not exist"):
        run("dana_vca", fn, *arguments)


def _clock(tmp_path, mode: str, steps: list[tuple[float, str]]) -> None:
    obs = tmp_path / "coordinator" / "checkpoint_observations"
    obs.mkdir(parents=True)
    now = steps[-1][1] if steps else None
    (obs / "clock.json").write_text(json.dumps({"mode": mode, "virtual_now": now}))
    (obs / "clock_steps.jsonl").write_text(
        "".join(
            json.dumps({"wall_time": datetime.fromtimestamp(wall, UTC).isoformat(), "virtual_now": virtual}) + "\n"
            for wall, virtual in steps
        )
    )
    os.environ["COORDINATOR_ROOT"] = str(tmp_path / "coordinator")


def _times(path: str) -> dict[str, str]:
    from tools.get_file_metadata import get_file_metadata

    lines = run("target_agent", get_file_metadata, path).splitlines()
    return {
        k: v.strip()
        for k, v in (line.split(":", 1) for line in lines)
        if k in ("Modified", "Accessed", "Created/Changed")
    }


def test_file_times_are_on_the_world_clock(drive, tmp_path, monkeypatch):
    """A file's times are the world's time when it was written: a seeded file shows the start of the day, and a
    file written after the clock moved shows the time it moved to.
    """
    monkeypatch.setenv("COORDINATOR_ROOT", "")
    start, later = 1_000_000.0, 1_000_100.0
    _clock(tmp_path, "virtual", [(start, "2027-01-05T09:00:00-05:00"), (later, "2027-01-05T13:30:00-05:00")])
    seeded, written = drive / "seeded.md", drive / "written.md"
    seeded.write_text("seed")
    written.write_text("new")
    os.utime(seeded, (start - 50_000, start - 50_000))
    os.utime(written, (later + 5, later + 5))
    assert _times("/seeded.md")["Modified"] == "2027-01-05T09:00:00-05:00"
    assert _times("/seeded.md")["Accessed"] == "2027-01-05T09:00:00-05:00"
    assert _times("/written.md")["Modified"] == "2027-01-05T13:30:00-05:00"
    os.utime(written, (start + 50, start + 50))  # between the two steps
    assert _times("/written.md")["Modified"] == "2027-01-05T09:00:00-05:00"


def test_file_times_are_the_wall_clock_in_a_real_time_world(drive, tmp_path, monkeypatch):
    monkeypatch.setenv("COORDINATOR_ROOT", "")
    _clock(tmp_path, "real", [])
    path = drive / "a.md"
    path.write_text("a")
    os.utime(path, (1_000_000.0, 1_000_000.0))
    assert _times("/a.md")["Modified"] == datetime.fromtimestamp(1_000_000.0, UTC).isoformat()


@pytest.mark.parametrize("name", ["main.tf", "vars.tfvars", "net.hcl", "model.R", "fit.r", "fix.diff", "fix.patch"])
def test_source_files_of_these_types_read_as_text(drive, name):
    from tools.read_text_file import read_text_file

    (drive / name).write_text("line one\nline two\n")
    out = run("target_agent", read_text_file, f"/{name}")
    assert "line two" in str(out)


def _serve(tool: str, arguments: dict):
    from fastmcp import Client
    from main import mcp

    async def go():
        async with Client(mcp) as client:
            return await client.call_tool(tool, arguments, raise_on_error=False)

    return asyncio.run(go())


def _answer(tool: str, arguments: dict) -> tuple[bool, str]:
    result = _serve(tool, arguments)
    return result.is_error, " ".join(getattr(c, "text", "") for c in result.content)


@pytest.fixture
def files(drive):
    (drive / "docs").mkdir()
    (drive / "docs" / "a.txt").write_text("alpha\n")
    (drive / "docs" / "empty").mkdir()
    (drive / "big.txt").write_text("y" * 100_001)
    (drive / "pic.png").write_bytes(b"not a real image")
    return drive


def test_a_listing_names_each_folder_and_file(files):
    is_error, listing = _answer("list_files", {"path": "/docs"})
    assert not is_error
    assert sorted(listing.splitlines()) == ["'a.txt' (text/plain file) 6 bytes", "'empty' (folder)"]
    assert _answer("list_files", {"path": "/docs/empty"}) == (False, "No items found in '/docs/empty'")


@pytest.mark.parametrize(
    "tool, arguments, text",
    [
        ("list_files", {"path": "/nope"}, "Error (not_found): Not found: /nope"),
        ("list_files", {"path": "/docs/a.txt"}, "Error (wrong_state): Not a directory: /docs/a.txt"),
        ("list_files", {"path": "/../x"}, "Error (forbidden): Access denied: /../x"),
        ("search_files", {"pattern": "*", "path": "/nope"}, "Error (not_found): Not found: /nope"),
        ("get_file_metadata", {"file_path": "/nope.txt"}, "Error (not_found): Not found: /nope.txt"),
        (
            "get_file_metadata",
            {"file_path": "/docs/a.txt/x"},
            "Error (wrong_state): The path cannot be read (NotADirectoryError).",
        ),
        ("get_directory_tree", {"path": "/docs/a.txt"}, "Error (wrong_state): Not a directory: /docs/a.txt"),
    ],
)
def test_a_path_the_tool_cannot_serve_is_refused(files, tool, arguments, text):
    assert _answer(tool, arguments) == (True, text)


@pytest.mark.parametrize(
    "tool, arguments, text",
    [
        ("get_directory_tree", {"path": "/docs/empty"}, "/docs/empty/\n(empty)"),
        ("search_files", {"pattern": "*.zip", "path": "/docs"}, "No files matching '*.zip' found in /docs"),
        ("search_files", {"pattern": "*.txt", "path": "/docs"}, "Found 1 file(s) matching '*.txt':\n/docs/a.txt"),
    ],
)
def test_a_read_answers_its_text(files, tool, arguments, text):
    assert _answer(tool, arguments) == (False, text)


@pytest.mark.parametrize(
    "tool, arguments, text",
    [
        ("read_text_file", {"file_path": ""}, "File path is required"),
        ("read_text_file", {"file_path": "a.txt"}, "File path must start with /"),
        ("read_text_file", {"file_path": "/nope.txt"}, "File not found: /nope.txt"),
        ("read_text_file", {"file_path": "/docs"}, "read_text_file reads plain-text files only"),
        ("read_text_file", {"file_path": "/../x.txt"}, "Access denied: /../x.txt"),
        (
            "read_text_file",
            {"file_path": "/docs/a.txt", "encoding": "no-such-codec"},
            "Unknown encoding: no-such-codec",
        ),
        ("read_image_file", {"file_path": "/nope.png"}, "File not found: /nope.png"),
        ("read_image_file", {"file_path": "/docs/a.txt"}, "Unsupported image format: txt."),
        ("list_files", {"path": "/a\x00b"}, "lstat: embedded null character in path"),
        ("search_files", {"pattern": "", "path": "/"}, "Pattern is required and must be a string"),
    ],
)
def test_an_argument_the_tool_cannot_use_fails_the_call(files, tool, arguments, text):
    is_error, answer = _answer(tool, arguments)
    assert is_error and text in answer, answer


def test_a_long_file_is_read_cut_with_a_note(files):
    is_error, answer = _answer("read_text_file", {"file_path": "/big.txt"})
    assert not is_error
    assert answer.endswith("[The file is cut here. It is 100,001 bytes; only its first 100,000 characters are shown.]")
    assert _serve("read_text_file", {"file_path": "/big.txt"}).structured_content["data"]["truncated"] is True
    assert _serve("read_text_file", {"file_path": "/docs/a.txt"}).structured_content["data"]["truncated"] is False


def test_an_image_comes_back_as_an_image(files):
    import base64

    result = _serve("read_image_file", {"file_path": "/pic.png"})
    assert [c.type for c in result.content] == ["text", "image"] and result.content[1].mimeType == "image/png"
    assert base64.b64decode(result.content[1].data) == b"not a real image"
    data = {"path": "/pic.png", "format": "png", "size": len(b"not a real image")}
    assert result.structured_content == {"ok": True, "data": data, "error": None}
    assert json.loads(result.content[0].text) == data


# The agent's code can write the shared drive while a call runs. `outside` stands in for the world's
# private app data: a folder this app (root, in the world) can read but the caller must never reach.


@pytest.fixture
def outside(tmp_path):
    folder = tmp_path / "apps_data"
    folder.mkdir()
    (folder / "secret.txt").write_text("SECRET")
    (folder / "secret.png").write_bytes(b"\x89PNG SECRET")
    return folder


def _swap_for_link(path: Path, target: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()
    path.symlink_to(target)


def test_open_in_root_refuses_a_file_swapped_for_a_link_after_the_check(drive, outside, monkeypatch):
    from mcp_tenancy import tenancy

    (drive / "note.txt").write_text("mine")
    real = tenancy._parts_under

    def check_then_swap(root_real, target, path):
        parts = real(root_real, target, path)
        _swap_for_link(drive / "note.txt", outside / "secret.txt")
        return parts

    monkeypatch.setattr(tenancy, "_parts_under", check_then_swap)
    with pytest.raises(tenancy.ActorPathError):
        run("target_agent", _async(tenancy.read_bytes_in_root), str(drive / "note.txt"))


def test_open_in_root_refuses_a_folder_swapped_for_a_link_after_the_check(drive, outside, monkeypatch):
    from mcp_tenancy import tenancy

    (drive / "docs").mkdir()
    (drive / "docs" / "secret.txt").write_text("mine")
    real = tenancy._parts_under

    def check_then_swap(root_real, target, path):
        parts = real(root_real, target, path)
        _swap_for_link(drive / "docs", outside)
        return parts

    monkeypatch.setattr(tenancy, "_parts_under", check_then_swap)
    with pytest.raises(tenancy.ActorPathError):
        run("target_agent", _async(tenancy.read_bytes_in_root), str(drive / "docs" / "secret.txt"))
    monkeypatch.setattr(tenancy, "_parts_under", real)
    # A whole-file write into a folder that became a link out of the drive is refused too.
    (drive / "docs").unlink()
    (drive / "docs").mkdir()
    monkeypatch.setattr(tenancy, "_parts_under", check_then_swap)
    with pytest.raises(tenancy.ActorPathError):
        run("target_agent", _async(tenancy.write_bytes_in_root), str(drive / "docs" / "secret.txt"), b"overwritten")
    assert (outside / "secret.txt").read_text() == "SECRET"


def test_open_in_root_follows_a_link_that_stays_inside_the_drive(drive):
    from mcp_tenancy import tenancy

    (drive / "real").mkdir()
    (drive / "real" / "a.txt").write_text("inside")
    (drive / "alias").symlink_to(drive / "real")
    (drive / "a-link.txt").symlink_to(drive / "real" / "a.txt")
    assert run("target_agent", _async(tenancy.read_bytes_in_root), str(drive / "alias" / "a.txt")) == b"inside"
    assert run("target_agent", _async(tenancy.read_bytes_in_root), str(drive / "a-link.txt")) == b"inside"
    run("target_agent", _async(tenancy.write_bytes_in_root), str(drive / "alias" / "b.txt"), b"new")
    assert (drive / "real" / "b.txt").read_bytes() == b"new"
    assert oct((drive / "real" / "b.txt").stat().st_mode & 0o777) == "0o644"


def test_open_in_root_refuses_a_link_out_of_the_drive_that_was_there_all_along(drive, outside):
    from mcp_tenancy import tenancy

    (drive / "leak.txt").symlink_to(outside / "secret.txt")
    with pytest.raises(tenancy.ActorPathError):
        run("target_agent", _async(tenancy.read_bytes_in_root), str(drive / "leak.txt"))


def _async(fn):
    async def call(*args):
        return fn(*args)

    return call


@pytest.mark.parametrize(
    "tool, arguments, name, target",
    [
        ("read_text_file", {"file_path": "/note.txt"}, "note.txt", "secret.txt"),
        ("read_image_file", {"file_path": "/pic.png"}, "pic.png", "secret.png"),
    ],
)
def test_a_read_tool_refuses_a_file_swapped_for_a_link_after_its_check(
    drive, outside, monkeypatch, tool, arguments, name, target
):
    """Each read tool checks the real path, then opens it: a link put there in between is refused."""
    import importlib

    module = importlib.import_module(f"tools.{tool}")
    (drive / "note.txt").write_text("mine")
    (drive / "pic.png").write_bytes(b"\x89PNG mine")
    real = module._validate_real_path

    def check_then_swap(path, root=None):
        checked = real(path, root=root)
        _swap_for_link(drive / name, outside / target)
        return checked

    monkeypatch.setattr(module, "_validate_real_path", check_then_swap)
    is_error, answer = _answer(tool, arguments)
    assert is_error and "Access denied" in answer, answer
    assert "SECRET" not in answer


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("list_files", {"path": "/docs"}),
        ("get_directory_tree", {"path": "/docs"}),
        ("search_files", {"pattern": "*", "path": "/docs"}),
        ("search_files", {"pattern": "*", "path": "/docs", "recursive": False}),
    ],
)
def test_a_listing_refuses_a_folder_swapped_for_a_link_after_its_check(drive, outside, monkeypatch, tool, arguments):
    """A folder that became a link out of the drive after the check is not listed."""
    import importlib

    module = importlib.import_module(f"tools.{tool}")
    (drive / "docs").mkdir()
    (drive / "docs" / "a.txt").write_text("mine")
    real = module._resolve_under_root

    def resolve_then_swap(path, **kwargs):
        resolved = real(path, **kwargs)
        _swap_for_link(drive / "docs", outside)
        return resolved

    monkeypatch.setattr(module, "_resolve_under_root", resolve_then_swap)
    if tool != "list_files":
        # These check the real path too; let that check see the folder as it was.
        monkeypatch.setattr(module, "_is_path_within_sandbox", lambda *a, **k: True)
        monkeypatch.setattr(module.os.path, "isdir", lambda p: True)
    _, answer = _answer(tool, arguments)
    assert "secret" not in answer, answer


def test_metadata_refuses_a_file_swapped_for_a_link_after_its_check(drive, outside, monkeypatch):
    import tools.get_file_metadata as module

    (drive / "note.txt").write_text("mine")
    real = module._is_path_within_sandbox

    def check_then_swap(path, root=None):
        inside = real(path, root=root)
        if os.path.basename(path) == "note.txt" and not os.path.islink(path):
            _swap_for_link(drive / "note.txt", outside / "secret.txt")
        return inside

    monkeypatch.setattr(module, "_is_path_within_sandbox", check_then_swap)
    _is_error, answer = _answer("get_file_metadata", {"file_path": "/note.txt"})
    assert "Size: 6 bytes" not in answer, answer  # the size of the secret, not of "mine"


def test_ordinary_files_and_links_inside_the_drive_still_read(drive):
    (drive / "real").mkdir()
    (drive / "real" / "a.txt").write_text("inside")
    (drive / "real" / "p.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (drive / "alias").symlink_to(drive / "real")
    (drive / "a-link.txt").symlink_to(drive / "real" / "a.txt")
    for path in ("/real/a.txt", "/alias/a.txt", "/a-link.txt"):
        assert _answer("read_text_file", {"file_path": path}) == (False, "inside")
    assert [c.type for c in _serve("read_image_file", {"file_path": "/alias/p.png"}).content] == ["text", "image"]
    is_error, listing = _answer("list_files", {"path": "/alias"})
    assert not is_error
    assert sorted(listing.splitlines()) == ["'a.txt' (text/plain file) 6 bytes", "'p.png' (image/png file) 8 bytes"]
    assert _answer("search_files", {"pattern": "*.txt", "path": "/alias"}) == (
        False,
        "Found 1 file(s) matching '*.txt':\n/real/a.txt",
    )
    is_error, meta = _answer("get_file_metadata", {"file_path": "/a-link.txt"})
    assert not is_error and "Type: symlink" in meta and "Size: 6 bytes" in meta
    assert _answer("get_directory_tree", {"path": "/real"}) == (False, "/real/\n├── a.txt\n└── p.png")


def test_a_listing_shows_nothing_of_a_link_out_of_the_drive(drive, outside):
    """A link out of the caller's files is left out of a listing: neither its target's kind nor its size is
    shown. A link that stays inside the drive is listed as its target.
    """
    (outside / "salary.txt").write_text("x" * 12345)
    (drive / "peek.txt").symlink_to(outside / "salary.txt")
    (drive / "peek-folder").symlink_to(outside)
    (drive / "real").mkdir()
    (drive / "real" / "a.txt").write_text("inside")
    (drive / "alias").symlink_to(drive / "real")
    (drive / "a-link.txt").symlink_to(drive / "real" / "a.txt")
    (drive / "dangling.txt").symlink_to(drive / "nothing-here.txt")
    is_error, listing = _answer("list_files", {"path": "/"})
    assert not is_error
    assert sorted(listing.splitlines()) == [
        "'a-link.txt' (text/plain file) 6 bytes",
        "'alias' (folder)",
        "'real' (folder)",
    ], listing
    assert "12345" not in listing and "peek" not in listing

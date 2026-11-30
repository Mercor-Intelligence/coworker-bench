"""The apps share code by installing a package from `apps/_shared`, not by copying it."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "coworker_bench"
APPS = SRC / "environment" / "apps"


def test_the_mail_app_reads_its_mailbox_with_the_world_contract_reader():
    """The coordinator and the grader read the mailbox with `world_contract.mailfmt.Mbox`; the mail app's
    `UTF8Mbox` builds on it and adds only its lock, so all three parse a message alike.
    """
    mail = APPS / "mail" / "utils" / "mbox_utils.py"
    [cls] = [
        n
        for n in ast.walk(ast.parse(mail.read_text(encoding="utf-8")))
        if isinstance(n, ast.ClassDef) and n.name == "UTF8Mbox"
    ]
    assert [ast.unparse(b) for b in cls.bases] == ["Mbox"]
    assert "from world_contract.mailfmt import Mbox\n" in mail.read_text(encoding="utf-8")
    assert {n.name for n in cls.body if isinstance(n, ast.FunctionDef)} == {"lock"}


SIMCLOCKS = {
    app: APPS / app / "utils" / "simclock.py" for app in ("calendar", "chat", "filesystem", "mail", "spreadsheets")
}
# What a reader of the clock file must survive: a missing or unreadable file, bad JSON or timestamp,
# a missing key, a file that is not an object, and a time at the edge of datetime's range.
CLOCK_READ_ERRORS = {"OSError", "ValueError", "KeyError", "TypeError", "AttributeError", "OverflowError"}
CLOCK_READERS = {"calendar": "now", "chat": "now", "filesystem": "_steps", "mail": "now", "spreadsheets": "world_now"}


def _function(path: Path, name: str) -> ast.FunctionDef:
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in {path}")


def _constant(path: Path, name: str):
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in {path}")


@pytest.mark.parametrize("app", sorted(SIMCLOCKS))
def test_every_clock_reader_survives_the_same_bad_clock_files(app):
    reader = _function(SIMCLOCKS[app], CLOCK_READERS[app])
    # The reader's own try; a try nested inside it (spreadsheets: an unknown zone name) is not
    # what this compares.
    handlers = [h for n in reader.body if isinstance(n, ast.Try) for h in n.handlers]
    assert handlers, f"{app}: the reader catches nothing"
    for handler in handlers:
        caught = {e.id for e in handler.type.elts} if isinstance(handler.type, ast.Tuple) else {handler.type.id}
        assert caught == CLOCK_READ_ERRORS, f"{app} catches {sorted(caught)}"


CLOCK = APPS / "_shared" / "world_contract" / "world_contract" / "clock.py"
COORDINATOR = SRC / "environment" / "coordinator"


def test_the_shared_clock_folder_is_the_one_the_coordinator_writes():
    store = (COORDINATOR / "state" / "store.py").read_text(encoding="utf-8")
    [default_root] = re.findall(r'^DEFAULT_COORDINATOR_ROOT = "([^"]+)"', store, re.M)
    [env] = re.findall(r'^COORDINATOR_ROOT_ENV = "([^"]+)"', store, re.M)
    assert _constant(CLOCK, "DEFAULT_COORDINATOR_ROOT") == default_root
    assert _constant(CLOCK, "COORDINATOR_ROOT_ENV") == env
    [steps] = re.findall(
        r'^CLOCK_STEPS_FILENAME = "([^"]+)"', (COORDINATOR / "clock.py").read_text(encoding="utf-8"), re.M
    )
    assert _constant(CLOCK, "CLOCK_STEPS_FILENAME") == steps


@pytest.mark.parametrize("app", sorted(SIMCLOCKS))
def test_the_clock_readers_take_the_clock_folder_from_world_contract(app):
    text = SIMCLOCKS[app].read_text(encoding="utf-8")
    assert "from world_contract.clock import" in text
    assert "COORDINATOR_ROOT" not in text and "checkpoint_observations" not in text


def test_the_office_file_reader_has_one_copy():
    found = [p.relative_to(SRC) for p in SRC.rglob("office_preview.py") if not {".venv", "build"} & set(p.parts)]
    assert found == [Path("environment/apps/_shared/world_contract/world_contract/office_preview.py")]


def test_mcp_tenancy_uses_mcp_actor_paths_and_keeps_no_copy():
    tenancy = APPS / "_shared" / "mcp_tenancy" / "mcp_tenancy"
    assert not (tenancy / "_actor_paths.py").exists()
    assert "from mcp_actor import paths as actor_paths\n" in (tenancy / "tenancy.py").read_text(encoding="utf-8")
    for app in ("filesystem", "mail", "spreadsheets"):
        assert '"mcp-actor"' in (APPS / app / "pyproject.toml").read_text(encoding="utf-8"), app

"""world_contract stays standard-library only, and loads the same under both of its names."""

from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path

import pytest
from test_call_took_effect import CODE_FAILED, CODE_OK, REFUSED, TOOK_EFFECT

PACKAGE_ROOT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "coworker_bench"
    / "environment"
    / "apps"
    / "_shared"
    / "world_contract"
)
PACKAGE = PACKAGE_ROOT / "world_contract"
LONG_NAME = "coworker_bench.environment.apps._shared.world_contract.world_contract"
MODULES = sorted(PACKAGE.glob("*.py"))


def _imports(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, 0
        elif isinstance(node, ast.ImportFrom):
            yield (node.module or ""), node.level


def test_the_package_has_its_modules():
    assert {p.name for p in MODULES} >= {"__init__.py", "envelope.py", "mailfmt.py"}


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_every_import_is_stdlib_or_relative(path):
    outside = [
        name for name, level in _imports(path) if level == 0 and name.split(".")[0] not in sys.stdlib_module_names
    ]
    assert outside == []


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.name)
def test_no_module_imports_the_package_by_an_absolute_name(path):
    absolute = [
        name
        for name, level in _imports(path)
        if level == 0 and (name.split(".")[0] in ("world_contract", "coworker_bench"))
    ]
    assert absolute == []


@pytest.fixture
def short_name(monkeypatch):
    """`world_contract` as an app sees it: the package folder on the path."""
    monkeypatch.syspath_prepend(str(PACKAGE_ROOT))
    for name in [n for n in sys.modules if n == "world_contract" or n.startswith("world_contract.")]:
        monkeypatch.delitem(sys.modules, name)
    yield importlib.import_module("world_contract.envelope")
    for name in [n for n in sys.modules if n == "world_contract" or n.startswith("world_contract.")]:
        del sys.modules[name]


def test_both_names_import_and_give_the_same_refusal_answers(short_name):
    long_name = importlib.import_module(f"{LONG_NAME}.envelope")
    assert short_name is not long_name
    assert importlib.import_module("world_contract.mailfmt").Mbox.__name__ == "Mbox"
    importlib.import_module(f"{LONG_NAME}.mailfmt")
    cases = [
        *REFUSED,
        *TOOK_EFFECT,
        ("code_execution_server_code_exec", CODE_FAILED),
        ("code_execution_server_code_exec", CODE_OK),
    ]
    for tool, text in cases:
        assert short_name.refusal(tool, text) == long_name.refusal(tool, text), (tool, text)
        assert short_name.failure(tool, text) == long_name.failure(tool, text), (tool, text)

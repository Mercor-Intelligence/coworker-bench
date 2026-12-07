"""Runs the conformance cases against one app: `pytest tests/apps/conformance --app chat`, from the app's own
folder.
"""

from __future__ import annotations

import importlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
APPS = HERE.parents[2] / "src" / "coworker_bench" / "environment" / "apps"
sys.path.insert(0, str(HERE))

_state: dict = {}


def pytest_addoption(parser):
    parser.addoption("--app", action="store", default=None, help="the app to run the conformance cases against")


def pytest_configure(config):
    app = config.getoption("--app")
    if not app:
        return
    work = Path(tempfile.mkdtemp(prefix=f"conformance-{app}-"))
    root, coordinator = work / "data", work / "coordinator"
    root.mkdir()
    adapter = importlib.import_module(f"adapters.{app}").ADAPTER
    os.environ.update(adapter.env(root), COORDINATOR_ROOT=str(coordinator))
    sys.path.insert(0, str(APPS / app))
    _state.update(app=app, adapter=adapter, root=root, coordinator=coordinator, main=importlib.import_module("main"))


@pytest.fixture
def h():
    from harness import Harness

    if not _state:
        pytest.skip("pass --app <name> to run the conformance cases")
    root, coordinator = _state["root"], _state["coordinator"]
    for path in (*root.iterdir(), *(coordinator.iterdir() if coordinator.exists() else ())):
        shutil.rmtree(path) if path.is_dir() else path.unlink()
    _state["adapter"].seed(root)
    return Harness(_state["main"], _state["adapter"], root, coordinator)

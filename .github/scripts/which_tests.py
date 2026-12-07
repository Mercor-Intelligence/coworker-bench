"""Says which tests each CI step runs, and fails when a test would fall through every step.

The core tests run in the repo's own env. Some tests need a module only a runtime's env has; they
call `pytest.importorskip("<module>")` and skip in the core run. RUNTIMES says which runtime env
runs the tests that need each module (`harbor` is a pinned package the step adds, not a runtime dir). App tests run in their app's env.

    python3 which_tests.py runtime <module>   test files that need <module>, one line, may be empty
    python3 which_tests.py apps               apps that have tests; fails on a test with no app
    python3 which_tests.py conformance        apps whose tools are kit tools; fails on one with no conformance adapter
    python3 which_tests.py skips <core-log> [<module>=<log> ...]
                                              fails if the core run (pytest -rs) skipped a test for a
                                              missing module and no runtime step's run (its -rs log,
                                              given as <module>=<log>) ran that file without a skip
    python3 which_tests.py own-skips <module> <log>
                                              fails if a runtime step's run (pytest -rs) skipped a
                                              test for <module>, the module that step is for
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# module a test skips without -> the runtime env that has it
RUNTIMES = {
    "fastmcp": "runtimes/environment",
    "langfuse": "runtimes/agent",
    "harbor": "runtimes/agent + harbor==0.24.0",
}

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"


def runtime_tests(module: str) -> list[str]:
    """Test files (relative to the repo root) that skip themselves when `module` or a submodule of it is missing."""
    needs = re.compile(r"""importorskip\(\s*["']""" + re.escape(module) + r"""(\.[\w.]+)?["']""")
    return sorted(
        str(path.relative_to(ROOT)) for path in TESTS.glob("*.py") if needs.search(path.read_text(encoding="utf-8"))
    )


def app_tests() -> list[str]:
    """Apps with a tests/apps/test_<app>.py. Exits non-zero if a test file has no app to run in."""
    apps, orphans = [], []
    for test in sorted((TESTS / "apps").glob("test_*.py")):
        app = test.stem.removeprefix("test_")
        (apps if (ROOT / "src/coworker_bench/environment/apps" / app / "pyproject.toml").is_file() else orphans).append(
            app
        )
    for app in orphans:
        print(
            f"::error::tests/apps/test_{app}.py has no src/coworker_bench/environment/apps/{app}/pyproject.toml to run in",
            file=sys.stderr,
        )
    if orphans:
        sys.exit(1)
    return apps


def conformance_apps() -> list[str]:
    """Apps that write their tools with `kit_tool`. Each must have a conformance adapter
    (tests/apps/conformance/adapters/<app>.py); exits non-zero for one that has none."""
    apps_dir = ROOT / "src/coworker_bench/environment/apps"
    apps = sorted(
        tools.parent.name
        for tools in apps_dir.glob("*/tools")
        if any("kit_tool" in path.read_text(encoding="utf-8") for path in tools.glob("*.py"))
    )
    missing = [app for app in apps if not (TESTS / "apps/conformance/adapters" / f"{app}.py").is_file()]
    for app in missing:
        print(
            f"::error::{app} uses kit_tool but tests/apps/conformance/adapters/{app}.py does not exist", file=sys.stderr
        )
    if missing:
        sys.exit(1)
    return apps


# pytest -rs prints one line per skip reason, e.g.
#   SKIPPED [2] tests/test_x.py:14: could not import 'langfuse': No module named 'langfuse'
SKIP_LINE = re.compile(r"^SKIPPED \[\d+\] (?P<file>[^:]+):\d+: could not import '(?P<module>[^']+)'")


def missing_module_skips(log: str) -> list[tuple[str, str]]:
    """(test file, top-level module) for each skip in a `pytest -rs` log caused by a missing module."""
    found = []
    for line in log.splitlines():
        if match := SKIP_LINE.match(line.strip()):
            found.append((match["file"], match["module"].split(".")[0]))
    return found


def uncovered_skips(core_log: str, step_logs: dict[str, str | None]) -> list[str]:
    """Core-run skips for a missing module that no runtime step ran skip-free. A step's log is
    None when it ran nothing; a file skipped there for any module did not run there either."""
    holes = []
    for file, module in dict.fromkeys(missing_module_skips(core_log)):
        ran = any(
            file in runtime_tests(step_module) and log is not None and file not in dict(missing_module_skips(log))
            for step_module, log in step_logs.items()
        )
        if not ran:
            holes.append(f"{file} skipped in the core run without '{module}' and ran in no runtime step")
    return holes


def own_skips(log: str, module: str) -> list[str]:
    """Skips in a runtime step's log for the module that step exists to provide. Such a test ran
    nowhere: it skips in the core run too, so a green step would hide it."""
    files = dict.fromkeys(file for file, skipped in missing_module_skips(log) if skipped == module)
    return [
        f"{file} skipped in the {RUNTIMES[module]} step: could not import '{module}', the module this step is for"
        for file in files
    ]


def main(argv: list[str]) -> None:
    match argv:
        case ["runtime", module]:
            print(" ".join(runtime_tests(module)))
        case ["apps"]:
            print(" ".join(app_tests()))
        case ["conformance"]:
            print(" ".join(conformance_apps()))
        case ["skips", core_log, *steps]:
            step_logs = {}
            for step in steps:
                module, _, log = step.partition("=")
                if module not in RUNTIMES:
                    sys.exit(f"{module} is not a runtime module: {sorted(RUNTIMES)}")
                step_logs[module] = Path(log).read_text(encoding="utf-8") if Path(log).is_file() else None
            holes = uncovered_skips(Path(core_log).read_text(encoding="utf-8"), step_logs)
            for hole in holes:
                print(f"::error::{hole}", file=sys.stderr)
            if holes:
                sys.exit(1)
            print("every test skipped in the core run for a missing module ran in a runtime's env")
        case ["own-skips", module, log]:
            holes = own_skips(Path(log).read_text(encoding="utf-8"), module)
            for hole in holes:
                print(f"::error::{hole}", file=sys.stderr)
            if holes:
                sys.exit(1)
            print(f"no test skipped for want of '{module}' in the {RUNTIMES[module]} step")
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

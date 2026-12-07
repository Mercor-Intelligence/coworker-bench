"""The project is Apache-2.0, copyright Mercor, and says so in the files a reader or a tool looks at."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_license_names_the_copyright_holder_and_keeps_the_apache_text():
    text = (ROOT / "LICENSE").read_text()
    assert "Apache License\n                           Version 2.0, January 2004" in text
    assert "   Copyright 2026 Mercor\n" in text
    assert "[yyyy]" not in text and "[name of copyright owner]" not in text


def test_a_notice_file_names_the_project_and_holder():
    notice = (ROOT / "NOTICE").read_text()
    assert notice.startswith("Coworker Bench\nCopyright 2026 Mercor\n")


def test_the_package_declares_its_license():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == "Apache-2.0"


def test_the_runtimes_declare_the_license():
    for rel in ("runtimes/agent/pyproject.toml", "runtimes/environment/pyproject.toml"):
        project = tomllib.loads((ROOT / rel).read_text())["project"]
        assert project.get("license") == "Apache-2.0", rel


def test_every_app_and_shared_package_declares_the_license():
    apps = ROOT / "src" / "coworker_bench" / "environment" / "apps"
    found = [p for p in apps.rglob("pyproject.toml") if ".venv" not in p.parts]
    assert len(found) >= 11, found
    for path in found:
        project = tomllib.loads(path.read_text())["project"]
        assert project.get("license") == "Apache-2.0", path.relative_to(ROOT)


def test_security_policy_says_how_to_report_privately():
    text = (ROOT / "SECURITY.md").read_text()
    assert "Report a vulnerability" in text and "private vulnerability reporting" in text
    assert "@" not in text


def test_contributing_states_the_license_and_links_it():
    text = (ROOT / "CONTRIBUTING.md").read_text()
    assert "still being confirmed" not in text
    assert "Apache-2.0" in text and "(LICENSE)" in text
    assert "Mercor" not in text

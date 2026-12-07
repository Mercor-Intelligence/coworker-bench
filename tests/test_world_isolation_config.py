"""What keeps the agent's container away from the world's private state, read from the files that set it up:
file modes in the images, what each image holds, where secrets go, and which address each app listens on.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
APPS = REPO / "src/coworker_bench/environment/apps"
TEMPLATES = REPO / "src/coworker_bench/harbor/templates"
DOCKER = REPO / "docker"
APP_NAMES = sorted(p.parent.name for p in APPS.glob("*/main.py"))


def test_world_dockerfile_makes_the_compiled_world_root_only():
    text = (TEMPLATES / "world.Dockerfile").read_text()
    assert re.search(r"^RUN chmod -R go-rwx /app/world$", text, re.M)


def test_grader_image_copies_grader_code_owner_only():
    text = (DOCKER / "harbor-grader.Dockerfile").read_text()
    assert "COPY --chmod=0700 ctx/core/ /app/" in text
    assert "chmod -R go-rwx /app/.venv" in text


def test_base_image_entrypoint_is_owner_only():
    text = (DOCKER / "harbor-base.Dockerfile").read_text()
    assert "COPY --chmod=0700 ctx/container/ /opt/coworker-bench/" in text


def test_sandbox_user_is_10001_and_not_root():
    text = (DOCKER / "substrate.Dockerfile").read_text()
    assert "useradd --system --uid 10001 --gid 10001" in text
    assert "--shell /usr/sbin/nologin" in text


def test_agent_container_mounts_world_logs_read_only():
    text = (TEMPLATES / "docker-compose.yaml").read_text()
    assert '"world_logs:/logs/world:ro"' in text


def test_agent_and_base_image_lists_hold_no_grading_or_world_files():
    agent = (DOCKER / "harbor-agent.contents.txt").read_text().splitlines()
    base = (DOCKER / "harbor-base.contents.txt").read_text().splitlines()
    for line in agent:
        assert not re.search(r"/(grader|task|compiler|environment|harbor)/", line), line
        assert not re.search(r"(checks\.json|judge_instructions|oracle|solution|\.env$|netrc|npmrc)", line), line
    assert base == [
        "ctx/container/world_entrypoint.sh",
        "ctx/container/world_model_probe.py",
        "ctx/core/provider_env.py",
        "ctx/core/versions.py",
    ]


def test_grader_image_list_holds_no_world_runtime_or_prompts():
    lines = (DOCKER / "harbor-grader.contents.txt").read_text().splitlines()
    for line in lines:
        # world_contract (result envelope, mail format) is the one app-tree package the grader reads.
        assert "/apps/" not in line.replace("/apps/_shared/world_contract/", "/"), line
        assert "/gateway/" not in line and "vca_prompt" not in line, line
        assert not line.endswith(("runtime.py", "middleware.py", "boot.py", "server.py")), line


def test_package_templates_reference_keys_never_values():
    from_package = (REPO / "src/coworker_bench/harbor/package.py").read_text()
    assert '"${{{name}:-}}"' in from_package  # _env_lines
    for name in ("task.toml", "docker-compose.yaml"):
        text = (TEMPLATES / name).read_text()
        for m in re.finditer(r"(API_KEY|AUTH_TOKEN|SECRET)[A-Z_]*\s*[:=]\s*\"([^\"]*)\"", text):
            assert m.group(2).startswith("${"), m.group(0)


@pytest.mark.parametrize("app", APP_NAMES)
def test_each_app_listens_on_loopback_only(app):
    """The gateway is the only caller an app should have. Ports on a container's other interfaces are reachable
    from every other container on the compose network, `expose:` or not.
    """
    text = (APPS / app / "main.py").read_text()
    assert 'host="0.0.0.0"' not in text
    assert 'host="127.0.0.1"' in text


def test_the_gateway_dials_its_apps_on_loopback():
    text = (REPO / "src/coworker_bench/environment/gateway/services.py").read_text()
    assert 'return f"http://127.0.0.1:{port}/mcp"' in text
    assert "container-private" not in text


@pytest.mark.parametrize("app", ["calendar", "code"])
def test_calendar_and_code_refuse_a_caller_outside_the_cast(app):
    text = (APPS / app / "main.py").read_text()
    assert "CallerMiddleware(known=in_cast)" in text


def test_the_apps_find_the_cast_where_the_compiler_puts_it():
    caller = (APPS / "_shared/app_kit/app_kit/caller.py").read_text()
    compiler = (REPO / "src/coworker_bench/compiler/apps.py").read_text()
    default = re.search(r'^DEFAULT_CAST_TABLE = "([^"]+)"$', caller, re.M)
    compiled = re.search(r'^ACTOR_FS_TENANCY_PATH = "([^"]+)"$', compiler, re.M)
    assert default and compiled and default.group(1) == compiled.group(1)

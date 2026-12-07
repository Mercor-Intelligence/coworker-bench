"""The Harbor package's agent timeout and the agent's reach: nothing of the task lands in `main`."""

import json
import re
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from coworker_bench.harbor.package import AGENT_TIMEOUT_GRACE_SEC, render_package


def _package(root: Path, timeout: int, run_defaults=None, max_steps: int = 200, extra_args=None, compiled_model=None):
    task = root / "sample"
    build = task / "build"
    (build / "seed_filesystem").mkdir(parents=True)
    values = {"max_steps": max_steps, **({} if timeout is None else {"timeout": timeout})}
    config = {"agent_config_values": values}
    (build / "agent_config.json").write_text(json.dumps(config))
    (build / "initial_messages.json").write_text(
        json.dumps([{"role": "system", "content": "sys"}, {"role": "user", "content": "kick"}])
    )
    if extra_args is not None:
        (build / "orchestrator_extra_args.json").write_text(json.dumps(extra_args))
    if compiled_model is not None:
        (build / "orchestrator_config.json").write_text(json.dumps({"model": compiled_model}))
    (task / "task.manifest.json").write_text("{}")
    model = SimpleNamespace(
        goldExecution=None, model_dump=lambda **kwargs: {"runDefaults": run_defaults} if run_defaults else {}
    )
    with patch("coworker_bench.harbor.package.load_manifest", return_value=model):
        return render_package(task, root / "out", snapshot="pinned")


class PackageLimitTests(unittest.TestCase):
    def test_agent_timeout_is_loop_timeout_plus_grace(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(Path(tmp), timeout=3600)
            toml = tomllib.loads((pkg.out_dir / "task.toml").read_text())
            self.assertEqual(toml["agent"]["timeout_sec"], 3600 + AGENT_TIMEOUT_GRACE_SEC)

    def test_main_container_env_carries_the_loop_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(Path(tmp), timeout=3600)
            toml = tomllib.loads((pkg.out_dir / "task.toml").read_text())
            env_timeout = toml["environment"]["env"]["CB_LOOP_TIMEOUT_SEC"]
            self.assertEqual(env_timeout, "3600")
            self.assertEqual(int(env_timeout), toml["agent"]["timeout_sec"] - AGENT_TIMEOUT_GRACE_SEC)

    def test_the_agent_container_holds_nothing_of_the_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(Path(tmp), timeout=3600)
            self.assertFalse((pkg.out_dir / "environment" / "agent").exists())
            dockerfile = (pkg.out_dir / "environment" / "Dockerfile").read_text()
            self.assertNotIn("COPY", dockerfile)
            self.assertNotIn("CB_HARBOR_BUILD_DIR", dockerfile)

    def test_verifier_enables_coworker_health_with_an_opt_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(Path(tmp), timeout=3600)
            toml = tomllib.loads((pkg.out_dir / "task.toml").read_text())
            env = toml["verifier"]["environment"]["env"]
            self.assertEqual(env["CB_RUN_HEALTH_COWORKERS"], "${CB_RUN_HEALTH_COWORKERS:-1}")
            self.assertNotIn("CB_RUN_HEALTH_COWORKERS", toml["environment"]["env"])

    def test_the_world_copy_excludes_the_target_agent_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(Path(tmp), timeout=3600)
            world = pkg.out_dir / "environment" / "world"
            for name in ("initial_messages.json", "agent_config.json", "orchestrator_extra_args.json"):
                self.assertFalse((world / name).exists(), name)


def _agent_env(pkg):
    return tomllib.loads((pkg.out_dir / "task.toml").read_text())["environment"]["env"]


class TaskRunDefaultsTests(unittest.TestCase):
    def test_the_package_carries_the_tasks_model_step_limit_and_extra_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(
                Path(tmp),
                timeout=3600,
                run_defaults={"model": "vendor/task-model"},
                max_steps=77,
                extra_args={"temperature": 0, "note": "a $ b"},
            )
            env = _agent_env(pkg)
            self.assertEqual(env["CB_AGENT_MODEL"], "vendor/task-model")
            self.assertEqual(env["CB_MAX_STEPS"], "77")
            self.assertEqual(json.loads(env["CB_AGENT_EXTRA_ARGS"]), {"temperature": 0, "note": "a $ b"})

    def test_a_task_without_a_model_gets_the_default_model(self):
        from coworker_bench.versions import AGENT_MODEL

        with tempfile.TemporaryDirectory() as tmp:
            env = _agent_env(_package(Path(tmp), timeout=3600))
            self.assertEqual(env["CB_AGENT_MODEL"], AGENT_MODEL)
            self.assertEqual(json.loads(env["CB_AGENT_EXTRA_ARGS"]), {})

    def test_the_model_the_world_was_compiled_with_is_the_one_packaged(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(
                Path(tmp),
                timeout=3600,
                run_defaults={"model": "vendor/task-model"},
                compiled_model="vendor/compiled-model",
            )
            self.assertEqual(_agent_env(pkg)["CB_AGENT_MODEL"], "vendor/compiled-model")

    def test_text_harbor_would_expand_is_refused(self):
        from coworker_bench.harbor.package import PackageError

        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(PackageError):
            _package(Path(tmp), timeout=3600, extra_args={"k": "${HOME}"})


class PackageFormatTests(unittest.TestCase):
    def test_task_toml_carries_the_package_format(self):
        from coworker_bench.versions import PACKAGE_FORMAT_VERSION

        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(Path(tmp), timeout=3600)
            toml = tomllib.loads((pkg.out_dir / "task.toml").read_text())
            self.assertEqual(toml["metadata"]["coworker_bench_package_format"], PACKAGE_FORMAT_VERSION)

    def test_run_accepts_a_fresh_package(self):
        from coworker_bench.cli.main import package_format_error

        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(package_format_error(_package(Path(tmp), timeout=3600).out_dir))


class DefaultTimeoutTests(unittest.TestCase):
    def test_a_build_without_a_timeout_gets_the_one_default(self):
        from coworker_bench.versions import DEFAULT_LOOP_TIMEOUT_SEC

        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(Path(tmp), timeout=None)
            toml = tomllib.loads((pkg.out_dir / "task.toml").read_text())
            self.assertEqual(toml["environment"]["env"]["CB_LOOP_TIMEOUT_SEC"], str(DEFAULT_LOOP_TIMEOUT_SEC))


if __name__ == "__main__":
    unittest.main()


class PackageFormatAgentImageTests(unittest.TestCase):
    def test_a_package_whose_main_still_builds_on_the_base_image_is_refused(self):
        from coworker_bench.cli.main import package_format_error

        with tempfile.TemporaryDirectory() as tmp:
            pkg = _package(Path(tmp), timeout=3600).out_dir
            toml = (pkg / "task.toml").read_text()
            (pkg / "task.toml").write_text(
                re.sub(r"coworker_bench_package_format = \d+", "coworker_bench_package_format = 2", toml)
            )
            error = package_format_error(pkg)
        self.assertIn("is package format 2", error)
        self.assertIn("Re-package", error)

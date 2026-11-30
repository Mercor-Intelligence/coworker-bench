"""The package's env declarations: the world and the verifier declare every provider's variables as `${KEY:-}`,
resolved at run time; the agent's container declares none (the agent passes its own keys to the loop's
exec).
"""

import re
import tomllib
import unittest

from coworker_bench.harbor.package import TEMPLATES, _env_lines
from coworker_bench.provider_env import PROVIDER_ENV
from coworker_bench.versions import AGENT_MODEL, JUDGE_MODEL, VCA_MODEL

AWS = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_REGION_NAME"}

UNION = sorted({n for names in PROVIDER_ENV.values() for n in names})


def fields(agent=AGENT_MODEL, vca=VCA_MODEL, judge=JUDGE_MODEL):
    """The template fields `package` builds, for the three models."""
    return dict(
        slug="sample",
        snapshot="sample",
        snapshot_toml='"sample"',
        hub_org="coworker-bench",
        description_toml='"sample"',
        category_toml='"sample"',
        agent_timeout=3900,
        n_checks=1,
        judge_model=judge,
        vca_model=vca,
        vca_effort="none",
        base_image="base:local",
        agent_image="agent:local",
        grader_image="grader:local",
        loop_timeout=3600,
        agent_model_toml=f'"{agent}"',
        max_steps=200,
        agent_extra_args_toml='"{}"',
        package_format=1,
        default_loop_timeout=3600,
        world_env=_env_lines(UNION, toml=False),
        judge_env=_env_lines(UNION, toml=True),
    )


def render(**models):
    f = fields(**models)
    config = tomllib.loads((TEMPLATES / "task.toml").read_text().format(**f))
    compose = (TEMPLATES / "docker-compose.yaml").read_text().format(**f)
    world = set(re.findall(r"^      ([A-Z_0-9]+):", compose, re.M))
    return (
        set(config["environment"]["env"]),
        world,
        set(config["verifier"]["environment"]["env"]),
        config,
        compose,
    )


class ProviderEnvironmentTests(unittest.TestCase):
    def test_the_agent_container_declares_only_the_agent_settings_no_keys(self):
        agent, _, _, _, _ = render()
        self.assertEqual(
            {n for n in agent if n.endswith(("_KEY", "_TOKEN", "_ID", "_BASE")) or n.startswith("AWS")},
            set(),
            "no provider or gateway variable in [environment.env]",
        )
        self.assertIn("CB_AGENT_MODEL", agent)
        self.assertNotIn("CB_MODEL_PROVIDER", agent)
        self.assertNotIn("LITELLM_PROXY_API_KEY", agent)
        self.assertNotIn("OPENAI_REASONING_EFFORT", agent)
        self.assertNotIn("LLM_MAX_RETRIES", agent)

    def test_the_world_and_the_verifier_declare_every_providers_variables(self):
        _, world, judge, _, compose = render()
        for name in UNION:
            self.assertIn(f'{name}: "${{{name}:-}}"', compose)
            self.assertIn(name, judge, name)
            self.assertIn(name, world, name)
        self.assertIn("LITELLM_PROXY_API_KEY", world)
        self.assertIn("LITELLM_PROXY_API_BASE", world)
        self.assertIn("LITELLM_PROXY_API_KEY", judge)
        self.assertIn("LITELLM_PROXY_API_BASE", judge)
        self.assertIn("ANTHROPIC_BASE_URL", judge | world)
        self.assertIn("ANTHROPIC_AUTH_TOKEN", judge | world)
        self.assertTrue(world >= AWS, "the Bedrock keys are part of the union")

    def test_a_packaged_model_change_needs_no_env_change(self):
        _, world_a, judge_a, _, _ = render()
        _, world_b, judge_b, _, _ = render(judge="bedrock/anthropic.claude-x")
        self.assertEqual(world_a, world_b)
        self.assertEqual(judge_a, judge_b)

    def test_the_world_service_declares_the_coworker_effort_with_the_packaged_default(self):
        _, _, _, _, compose = render()
        self.assertIn('CB_VCA_REASONING_EFFORT: "${CB_VCA_REASONING_EFFORT:-none}"', compose)
        self.assertIn('CB_VCA_MODEL: "${CB_VCA_MODEL:-', compose)

    def test_each_role_gets_its_override_separately_from_its_packaged_model(self):
        _, _, _, config, compose = render()
        judge = config["verifier"]["environment"]["env"]
        self.assertEqual(judge["CB_JUDGE_MODEL"], "${CB_JUDGE_MODEL:-}")
        self.assertEqual(judge["CB_PACKAGED_JUDGE_MODEL"], JUDGE_MODEL)
        self.assertEqual(judge["CB_MODEL_PROVIDER"], "${CB_MODEL_PROVIDER:-}")
        self.assertIn('CB_VCA_MODEL: "${CB_VCA_MODEL:-}"', compose)
        self.assertIn(f'CB_PACKAGED_VCA_MODEL: "{VCA_MODEL}"', compose)
        self.assertIn('CB_MODEL_PROVIDER: "${CB_MODEL_PROVIDER:-}"', compose)

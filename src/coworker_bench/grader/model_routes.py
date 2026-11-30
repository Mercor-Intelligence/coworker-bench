"""Read the selected model routes for the grade, without sending a model request."""

from __future__ import annotations

import json

from pydantic import BaseModel

from coworker_bench.grader.run import Run
from coworker_bench.task.run_bundle import COORDINATOR_ROOT, member_name

_CONFIG_PATH = COORDINATOR_ROOT + "config/config.json"


class ModelRoute(BaseModel):
    """The configured model and provider. An unset effort leaves the provider's default."""

    model: str
    provider: str | None
    reasoning_effort: str | None


def model_route(model: str, effort: object) -> ModelRoute:
    import litellm

    try:
        provider = litellm.get_llm_provider(model)[1]
    except Exception:  # noqa: BLE001 - an unrecognized route does not invalidate a grade
        provider = None
    return ModelRoute(model=model, provider=provider, reasoning_effort=effort if isinstance(effort, str) else None)


def coworker_routes(run: Run) -> dict[str, ModelRoute]:
    """The model settings the world booted with, keyed by coworker ID."""
    raw = next((raw for name, raw in run.files.items() if member_name(name) == _CONFIG_PATH), b"{}")
    try:
        config = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    agents = config.get("agents") if isinstance(config, dict) else None
    if not isinstance(agents, dict):
        return {}
    routes = {}
    for actor, settings in agents.items():
        harness = settings.get("vca_harness_config") if isinstance(settings, dict) else None
        if not isinstance(harness, dict):
            continue
        model = harness.get("orchestrator_model")
        if not isinstance(model, str) or not model:
            continue
        args = harness.get("orchestrator_extra_args")
        effort = args.get("reasoning_effort") if isinstance(args, dict) else None
        routes[actor] = model_route(model, effort)
    return routes

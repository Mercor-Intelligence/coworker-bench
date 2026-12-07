"""The settings that override the coworkers' model and reasoning effort, read by the world at boot and by `cb run` preflight.

Standard library only, so host-side preflight can import it.
"""

from __future__ import annotations

import os
import sys

VCA_MODEL_ENV = "CB_VCA_MODEL"


def vca_model_override() -> str:
    """The coworkers' model from the package's runtime settings."""
    if "CB_PACKAGED_VCA_MODEL" not in os.environ:
        return os.environ.get(VCA_MODEL_ENV, "").strip()

    from coworker_bench.provider_env import resolve_role_model

    model, message = resolve_role_model(VCA_MODEL_ENV, os.environ)
    if message:
        print(message, file=sys.stderr)
    return model


VCA_EFFORT_ENV = "CB_VCA_REASONING_EFFORT"
# "default" sends no `reasoning_effort`.
VCA_EFFORTS = ("default", "none", "minimal", "low", "medium", "high", "xhigh")


def vca_effort() -> str:
    """The reasoning effort from `CB_VCA_REASONING_EFFORT`, lowercased, or "default" when blank.

    A value the provider would reject fails here, before the world boots."""
    effort = os.environ.get(VCA_EFFORT_ENV, "").strip().lower()
    if not effort:
        return "default"
    if effort not in VCA_EFFORTS:
        raise ValueError(f"{VCA_EFFORT_ENV}={effort!r} is not one of {', '.join(VCA_EFFORTS)}")
    return effort

"""Every model id and pinned version this package defaults to, in one place.

An environment variable (CB_VCA_MODEL, CB_JUDGE_MODEL) replaces a model for one run. Changing a value changes
what a run measures or how it is graded, so it is a reviewed change to this file and nowhere else.
"""

JUDGE_CLAUDE_CODE_VERSION = "2.1.308"

# The model under test: a compiled task's run config, and `cb run` with no --model.
AGENT_MODEL = "anthropic/claude-opus-5-5"
_DEEPSEEK_FLASH = "fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash"
MODEL_PROVIDER_PRESETS = {
    "fireworks": _DEEPSEEK_FLASH,
    "openrouter": "openrouter/deepseek/deepseek-v4.1-flash",
    "together": "together_ai/deepseek-ai/DeepSeek-V4.1-Flash",
    "deepseek": "deepseek/deepseek-flash",
}
# The coworkers' model. Changing it shifts how often coworkers make their moves and makes recorded gold runs stale.
VCA_MODEL = _DEEPSEEK_FLASH
# The assistant model on a person's laptop (`cb desktop --assistant`), unless CB_ASSISTANT_MODEL names another.
ASSISTANT_MODEL = AGENT_MODEL
# The judge's model when a grade names none and CB_JUDGE_MODEL is unset.
JUDGE_MODEL = _DEEPSEEK_FLASH
# The reasoning effort the package writes for the default coworker model. A run that changes
# CB_VCA_MODEL sets CB_VCA_REASONING_EFFORT for that model.
VCA_REASONING_EFFORT = "none"


# How long an agent episode may take when the task sets no `limits.timeout`. The packaged agent reads the
# task's value from its container and has no default of its own.
DEFAULT_LOOP_TIMEOUT_SEC = 3600
# Layout of a Harbor package. The packager stamps it into task.toml and `cb run` accepts only this value, so a
# package from another version is repackaged. Raise it when a package change would break older packages.
# Format 4: a kick-start ends with the filesystem note (harbor/package.py, FILESYSTEM_NOTE), which the
# reference agent needs to split instruction.md into its system and user turns.
PACKAGE_FORMAT_VERSION = 4
HARBOR_VERSION = "0.24.0"
NODE_VERSION = "22.22.3"
NODE_SHA256_BY_ARCH = {
    "amd64": "2e5d13569282d016861fae7c8f935e741693c269101a5bebcf761a5376d1f99f",
    "arm64": "1c4a9933a5e45bc88f54f70b5f91232c127ec49f1a5989d23fb85824c7adf9b7",
}

#!/usr/bin/env bash
# Rebuild fixtures/larkspur-proof-run from its task, examples/first-task. The fixture is compiler
# output: change the task under examples/first-task and rerun this, never edit the fixture by hand.
# Then rerun gateway_freeze.py --write and scripted_run.py --write and review the golden diff.
# tests/test_examples.py fails while the fixture and a fresh build of the example differ.
#
# GIT_DIR points nowhere so the build records no commit hash (orchestrator_config.json's revision),
# which would otherwise change on every commit and make the fixture churn.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
cd "$repo"
GIT_DIR=/dev/null CB_IMAGE= IMAGE_TAG= PYTHONPATH=src uv run -q --frozen python -m coworker_bench.compiler \
  examples/first-task \
  --build-dir tests/tool_surface/fixtures/larkspur-proof-run

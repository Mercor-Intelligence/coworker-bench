#!/usr/bin/env bash
# Harbor's reference solution (`harbor run -a oracle`): the manifest's gold leaf, played by the
# scripted harness from the agent's container against the world service. script.json beside this
# file holds the lowered script, the opening prompt and the loop config (the reference agent writes the
# same prompt and config at run time). The world finalizes its snapshot on sign_off, and Harbor's
# collect hook covers a script that stops without one. The script tells the world how it ended
# (--report-end) from this container. The world takes a voiding end from outside its own container
# only in a gold world (CB_WORLD_GOLD=1, the oracle's), so there a script that stops on a failed
# call voids the run; without CB_WORLD_GOLD the script's run is graded like an unreported end.
set -euo pipefail
WORLD_MCP="${CB_WORLD_MCP_URL:-http://world:8080/mcp/}"
SOLUTION_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_DIR="$(mktemp -d)"
python3 - "$SOLUTION_DIR/script.json" "$RUN_DIR" <<'PY'
import json, os, sys
script_path, run_dir = sys.argv[1:3]
with open(script_path) as f:
    script = json.load(f)
config = script["agentConfig"]
config["agent_config_id"] = "scripted_agent"
config.setdefault("agent_config_values", {})["script"] = script["target"]
with open(os.path.join(run_dir, "agent_config.json"), "w") as f:
    json.dump(config, f)
with open(os.path.join(run_dir, "initial_messages.json"), "w") as f:
    json.dump(script["initialMessages"], f)
PY
mkdir -p /logs/agent
cd /app/runtimes/agent && exec uv run --frozen python -m coworker_bench.agent.main \
  --trajectory-id "gold_$(python3 -c 'import uuid; print(uuid.uuid4().hex[:8])')" \
  --mcp-gateway-url "$WORLD_MCP" \
  --orchestrator-model scripted_agent \
  --initial-messages "$RUN_DIR/initial_messages.json" \
  --agent-config "$RUN_DIR/agent_config.json" \
  --output /logs/agent/trajectory.json \
  --report-end

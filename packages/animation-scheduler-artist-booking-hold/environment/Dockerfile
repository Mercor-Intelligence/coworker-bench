# The agent's container (Harbor's `main`): the agent image alone, which holds nothing of the world,
# the grader or the judge. It is the one container on the world's compose network: the reference
# agent, which runs on the host, relays its MCP requests to the world from here, the oracle's solve.sh
# runs the scripted loop here, and any other Harbor agent installs itself and runs here. Nothing of the
# task is copied in: instruction.md holds the agent's whole opening prompt.
FROM coworker-bench-agent:local

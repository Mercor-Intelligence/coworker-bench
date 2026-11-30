# The agent's image (Harbor's `main`): a bare OS with Python, curl, Node and uv, plus the agent loop
# and its locked libraries. Every packaged task's environment/Dockerfile is this image alone.
#
# `main` is the one container on the compose network the world serves. The reference agent
# (src/coworker_bench/harbor/agent.py) runs on the host and uses `main` to run the relay
# (src/coworker_bench/harbor/container/http_relay.py) for each MCP request to http://world:8080.
# The loop and its venv serve the oracle's solve.sh and the `cb preflight` model probe. Any other
# Harbor agent installs itself here (docs/your-own-agent.md).
#
# It holds none of the world and none of the grader or the judge. An agent here can read every file
# in it, so each file is copied in on purpose (AGENT_INCLUDES in src/coworker_bench/harbor/images.py).
#
# Build context: staged by coworker_bench.harbor.images.stage_agent_context.
# Build with `cb image build --target agent`.
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
ENV UV_NO_CACHE=1 UV_NO_DEV=1 DEBIAN_FRONTEND=noninteractive

# python3: the relay. curl: the collect step. nodejs, npm, python3-pip: a Harbor agent other than the
# reference agent installs itself in this container (docs/your-own-agent.md).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates coreutils curl nodejs npm python-is-python3 python3-pip python3.13 python3.13-venv util-linux \
 && rm -rf /var/lib/apt/lists/* \
 && update-ca-certificates \
 && update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.13 1

# `pip install` works in the system Python, as it does in the substrate: drop Debian's
# EXTERNALLY-MANAGED marker, which would refuse it.
RUN rm -f /usr/lib/python3*/EXTERNALLY-MANAGED && ln -sf /usr/bin/pip3 /usr/local/bin/pip

RUN python3 -m pip install --no-cache-dir --break-system-packages uv==0.13.5
ENV UV_PYTHON=/usr/bin/python3.13 \
    UV_PYTHON_DOWNLOADS=never

# The loop's own locked libraries and venv, for solve.sh and the preflight probe.
WORKDIR /app
COPY ctx/runtime/ /app/runtimes/agent/
RUN cd /app/runtimes/agent && uv sync --frozen --no-dev

# The loop itself.
COPY ctx/agent/ /app/src/coworker_bench/agent/

# The venv is final: a runtime `uv run` must not re-resolve.
ENV PYTHONPATH=/app/src \
    UV_NO_SYNC=1 \
    UV_OFFLINE=1
# No ENTRYPOINT: Harbor keeps this container alive and runs its execs in it.

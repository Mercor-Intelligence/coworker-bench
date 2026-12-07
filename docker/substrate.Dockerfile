FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
# No package cache survives into a layer (several hundred MB per venv otherwise).
ENV UV_NO_CACHE=1 \
    DEBIAN_FRONTEND=noninteractive

# gcc, libc6-dev: the code sandbox's LD_PRELOAD library. libreoffice-calc: the spreadsheet app
# recalculates formulas after every write. poppler-utils, python-is-python3, python3-pip: what the
# agent's code runs with.
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential ca-certificates coreutils curl file fonts-liberation gcc git libc6-dev libreoffice-calc libreoffice-core libsqlite3-dev netcat-openbsd nodejs npm passwd poppler-utils python-is-python3 python3-pip python3.13 python3.13-dev python3.13-venv socat util-linux \
 && rm -rf /var/lib/apt/lists/* \
 && update-ca-certificates \
 && update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.13 1

RUN python3 -m pip install --no-cache-dir --break-system-packages uv==0.13.5
ENV UV_PYTHON=/usr/bin/python3.13 \
    UV_PYTHON_DOWNLOADS=never

# The world's runtime: its own locked dependencies (runtimes/environment) and venv.
WORKDIR /app
COPY runtimes/environment/pyproject.toml runtimes/environment/uv.lock /app/runtimes/environment/
RUN cd /app/runtimes/environment \
 && uv sync --frozen --no-dev \
 && /app/runtimes/environment/.venv/bin/python -c 'import encodings'

# The code the image runs: the world and the agent loop. The task, compiler and grader code is not in
# this image or in the Harbor base image built on it; `cb gold` copies it in from the repo (see
# src/coworker_bench/check/README.md).
COPY src/coworker_bench/environment/ /app/src/coworker_bench/environment/
COPY src/coworker_bench/agent/ /app/src/coworker_bench/agent/
# The apps ship once, inside the environment tree; /app/apps is a symlink to it.
RUN mkdir -p /filesystem /.apps_data /app/world \
 && ln -s /app/src/coworker_bench/environment/apps /app/apps

# The user the code app runs each call as (CODE_SANDBOX_UID overrides the id). It is not root and has
# no capabilities, so a call cannot open the memory of any of the world's processes, which run as root.
RUN groupadd --system --gid 10001 sandbox \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin sandbox

# The code app runs agent code on the system Python, not the server's venv: the sandbox blocks
# /app, where the venv lives. What a model can import is src/coworker_bench/environment/apps/code/agent-requirements.txt.
RUN cd /app/apps/code \
 && mkdir -p /app/lib && gcc -shared -fPIC -O2 -o /app/lib/sandbox_fs.so sandbox_fs.c -ldl -lpthread && chmod 755 /app/lib/sandbox_fs.so \
 && rm -f /usr/lib/python3*/EXTERNALLY-MANAGED && ln -sf /usr/bin/pip3 /usr/local/bin/pip \
 && /usr/bin/python3 -m pip install --break-system-packages --no-cache-dir -q -r /app/apps/code/agent-requirements.txt

# One venv per app, each from its own lock.
RUN for server in /app/apps/*/; do \
      [ -f "$server/pyproject.toml" ] || continue; \
      ( cd "$server" && uv sync --frozen --all-extras --no-dev ) || exit 1; \
    done

# The agent loop's runtime: the coordinator runs every coworker turn from it, and Harbor runs the
# target agent from the same image.
COPY runtimes/agent/pyproject.toml runtimes/agent/uv.lock /app/runtimes/agent/
RUN cd /app/runtimes/agent \
 && uv sync --frozen --no-dev

# Every venv above is final: a runtime `uv run` must not re-resolve. UV_NO_SYNC stops it rebuilding
# a vendored path package (mcp_tenancy, mcp_schema, mcp_actor) it judges newer than its installed
# copy, which needs setuptools from an index a world container cannot reach, and the app then never
# starts. UV_NO_DEV keeps it from adding back the dev groups the venvs were synced without.
ENV PATH=/app/runtimes/environment/.venv/bin:$PATH \
    PYTHONPATH=/app/src \
    UV_SYSTEM_PYTHON=1 \
    UV_NO_SYNC=1 \
    UV_NO_DEV=1 \
    PORT=8080 \
    CB_WORLD_DIR=/app/world
EXPOSE 8080
CMD ["uv", "run", "--project", "/app/runtimes/environment", "uvicorn", "coworker_bench.environment.server:app", "--host", "0.0.0.0", "--port", "8080", "--timeout-keep-alive", "75"]

#!/bin/sh
# Runs the tool-surface freeze checks inside the world image's OS (debian trixie, as
# docker/substrate.Dockerfile builds it). Run it in a privileged container,
# because gateway_freeze.py isolates each run with `unshare -m`. The repo is mounted at /src.
set -eu
export DEBIAN_FRONTEND=noninteractive UV_PYTHON=/usr/bin/python3.13 UV_PYTHON_DOWNLOADS=never

apt-get update -q
apt-get install -y -q --no-install-recommends build-essential ca-certificates coreutils curl \
  fonts-liberation gcc git libc6-dev libreoffice-calc libreoffice-core libsqlite3-dev netcat-openbsd nodejs \
  npm passwd poppler-utils python-is-python3 python3-pip python3.13 python3.13-dev python3.13-venv socat util-linux
update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.13 1
rm -f /usr/lib/python3*/EXTERNALLY-MANAGED
python3 -m pip install -q --no-cache-dir "uv==${UV_VERSION:-0.13.5}"

# Stage /app the way tests/tool_surface/README.md describes.
mkdir -p /app/src/coworker_bench /filesystem /.apps_data /app/lib
cp -a /src/src/coworker_bench/environment /src/src/coworker_bench/agent /app/src/coworker_bench/
cp -a /src/runtimes /app/
# The apps ship once, inside the environment tree; /app/apps is a symlink to it.
ln -s /app/src/coworker_bench/environment/apps /app/apps
(cd /app/runtimes/environment && uv sync --frozen --no-dev)
(cd /app/runtimes/agent && uv sync --frozen --no-dev)
for d in /app/apps/*/; do
  [ -f "$d/pyproject.toml" ] && (cd "$d" && uv sync --frozen --all-extras --no-dev)
done
gcc -shared -fPIC -O2 -o /app/lib/sandbox_fs.so /app/apps/code/sandbox_fs.c -ldl -lpthread
# What the agent's code can import, as the image installs it: the scripted run runs code in the
# sandbox on the system Python.
python3 -m pip install -q --no-cache-dir -r /app/apps/code/agent-requirements.txt

cd /src
export UV_NO_SYNC=1 UV_NO_DEV=1
/app/runtimes/environment/.venv/bin/python tests/tool_surface/freeze.py
/app/runtimes/environment/.venv/bin/python tests/tool_surface/gateway_freeze.py
/app/runtimes/environment/.venv/bin/python tests/tool_surface/scripted_run.py

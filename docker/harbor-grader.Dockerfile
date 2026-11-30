# The verifier's image: the grader, the AI judge and what the judge's tools need, on a bare OS.
# Every packaged task's tests/Dockerfile is one thin layer on top of this.
#
# It holds none of the world's apps, gateway, coordinator runtime or coworker prompts, only the files
# the grader imports (see harbor-grader.contents.txt). The judge runs shell commands here and can read
# every file, so each file is copied in on purpose (GRADER_INCLUDES in
# src/coworker_bench/harbor/images.py).
#
# Build context: staged by coworker_bench.harbor.images.stage_grader_context.
# Build with `cb image build --target grader`.
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
ARG JUDGE_CLAUDE_CODE_VERSION
ENV UV_NO_CACHE=1 UV_NO_DEV=1 DEBIAN_FRONTEND=noninteractive

# What the judge's shell has to work with: LibreOffice to recalculate a spreadsheet, poppler to read
# a PDF, unzip for Office files, fonts for rendering. xz-utils unpacks Node below.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates coreutils curl fonts-liberation libreoffice-calc libreoffice-core poppler-utils python-is-python3 python3-pip python3.13 python3.13-venv unzip util-linux xz-utils \
 && rm -rf /var/lib/apt/lists/* \
 && update-ca-certificates \
 && update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.13 1

RUN python3 -m pip install --no-cache-dir --break-system-packages uv==0.13.5
ENV UV_PYTHON=/usr/bin/python3.13 \
    UV_PYTHON_DOWNLOADS=never

# The libraries a judge may import in its shell: the same list the world's code tool offers.
COPY ctx/judge-tools/requirements.txt /tmp/judge-tools-requirements.txt
RUN rm -f /usr/lib/python3*/EXTERNALLY-MANAGED \
 && python3 -m pip install --break-system-packages --no-cache-dir -q -r /tmp/judge-tools-requirements.txt \
 && rm /tmp/judge-tools-requirements.txt

# The grader's code (task model, grader, and the few compiler and coordinator files it imports) and
# its own venv at /app/.venv. Owner-only from the COPY itself, so a non-root process cannot read it.
COPY --chmod=0700 ctx/core/ /app/
RUN ( cd /app && uv sync --frozen --no-dev --no-install-project ) && chmod -R go-rwx /app/.venv

# Claude Code for the judge (claude-agent-sdk drives the CLI) on Node 22.
ARG NODE22=@NODE_VERSION@
ARG NODE_SHA256_AMD64=@NODE_SHA256_AMD64@
ARG NODE_SHA256_ARM64=@NODE_SHA256_ARM64@
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in amd64) n=x64; sha="$NODE_SHA256_AMD64" ;; arm64) n=arm64; sha="$NODE_SHA256_ARM64" ;; *) echo "unsupported arch $arch" >&2; exit 1 ;; esac; \
    archive="/tmp/node-v${NODE22}-linux-${n}.tar.xz"; \
    curl -fsSL "https://nodejs.org/dist/v${NODE22}/node-v${NODE22}-linux-${n}.tar.xz" -o "$archive"; \
    echo "$sha  $archive" | sha256sum -c -; \
    tar -xJf "$archive" -C /tmp && mv "/tmp/node-v${NODE22}-linux-${n}" /tmp/node22; \
    rm "$archive"; \
    export PATH="/tmp/node22/bin:$PATH"; \
    /tmp/node22/bin/node /tmp/node22/bin/npm install -g --prefix /opt/claude-code \
      @anthropic-ai/claude-code@${JUDGE_CLAUDE_CODE_VERSION}; \
    ln -s /opt/claude-code/bin/claude /usr/local/bin/claude; \
    rm -rf /tmp/node22 /root/.npm; \
    claude --version

# The SDK's bundled CLI predates the judge model it is asked for ("version 2.1.280 or newer is
# required" for claude-opus-5-5); without this swap every check grades as judge_unavailable.
RUN B=$(ls -d /app/.venv/lib/python3.*/site-packages/claude_agent_sdk/_bundled) && \
    rm -rf "$B/claude" && ln -s /usr/local/bin/claude "$B/claude" && "$B/claude" --version

COPY --chmod=0700 ctx/container/ /opt/coworker-bench/

ENV PYTHONPATH=/app/src \
    UV_NO_SYNC=1 \
    UV_OFFLINE=1
WORKDIR /app
# No ENTRYPOINT: Harbor keeps the verifier's container alive and runs tests/test.sh in it.

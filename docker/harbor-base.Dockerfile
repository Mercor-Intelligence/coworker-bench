# The Harbor base image: the substrate plus the world's entrypoint. The world service of every
# packaged task is one thin layer on top of it (src/coworker_bench/harbor/templates/world.Dockerfile).
# The agent's and the verifier's images are not built on it, so neither can read the world's apps,
# gateway or coordinator runtime.
#
# Build context: staged by coworker_bench.harbor.images.stage_base_context.
ARG BASE_IMAGE=coworker-bench-substrate:local
FROM ${BASE_IMAGE}

COPY --chmod=0700 ctx/container/ /opt/coworker-bench/
COPY ctx/core/ /app/src/coworker_bench/
RUN chmod u+x /opt/coworker-bench/world_entrypoint.sh
RUN rm -rf /app/src/coworker_bench/environment/README.md \
    /app/src/coworker_bench/agent/README.md

ENV ENV_URL=http://127.0.0.1:8080 \
    PORT=8080 \
    UV_OFFLINE=1
WORKDIR /app

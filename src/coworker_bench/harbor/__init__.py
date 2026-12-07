"""Running Coworker Bench tasks under the Harbor framework.

A package (src/coworker_bench/harbor/package.py) runs the world as its own compose service, the agent in
Harbor's `main` container, and the grader in a separate verifier container. This directory holds
what ships inside those containers: the installed agent (`agent.py`, imported by a Harbor process
that has only `harbor` on its path), the world entrypoint and grade script (`container/`), and the
base image they all build on (`base/`).
"""

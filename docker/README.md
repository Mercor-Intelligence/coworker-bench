# docker

The image recipes.

- `substrate.Dockerfile`: the base the world runs on. It holds the apps and their libraries, the
  world, the agent loop and the code sandbox. Build it from the repo root:
  `docker build -f docker/substrate.Dockerfile .`
- `harbor-base.Dockerfile`: the substrate plus the world's entrypoint. Every packaged task's world is
  one layer over it. Build it with `cb image build`.
- `harbor-agent.Dockerfile`: the agent's image (Harbor's `main`), built from a bare OS and not from the
  substrate. It holds Python, `uv`, `curl`, Node, the agent loop and the loop's locked libraries. It
  holds nothing of the world and nothing of grading. Build it with `cb image build --target agent`.
  - `main` is the only container on the world's network. The reference agent runs its loop on the
    host and sends each MCP request through a relay script that it runs with Python in `main`.
  - The reference agent writes its logs to `/logs/agent` in `main`. The world's logs are mounted
    read-only at `/logs/world`.
  - The oracle's `solution/solve.sh` and the model probe of `cb preflight` run the loop inside `main`.
  - Any other Harbor agent installs itself in `main` and runs there.
- `harbor-agent.contents.txt`: the exact list of files the agent image ships.
  `cb image contents --target agent --check` fails if it is out of date.
- `harbor-base.contents.txt`: the exact list of files the Harbor base image ships.
  `cb image contents --check` fails if it is out of date.
- `harbor-grader.Dockerfile`: the verifier's image, built from a bare OS and not from the substrate.
  It holds the grader, the AI judge and the libraries the judge's shell uses. Of the world it holds
  only the files the grader imports to read a run the way the world does: nine coordinator files
  (`deliveries.py`, `lifecycle.py`, `mail_recipients.py`, `tool_audience.py`, the trigger checker
  `checkpoints/check_occurrences.py` and the `models.py` of `agents/`, `checkpoints/`, `config/` and
  `events/`), the tool-name matcher `environment/utils/tool_names.py`, and `world_contract` (the result
  envelope and the mail format). It holds none of the world's apps, gateway, coordinator runtime or
  coworker prompts. `harbor-grader.contents.txt` lists every file.
  Every packaged task's verifier is one layer over it. Build it with
  `cb image build --target grader`.
- `harbor-grader.contents.txt`: the exact list of files the grader image ships.
  `cb image contents --target grader --check` fails if it is out of date.

Building the images needs Docker with BuildKit (the default builder in current Docker). The
substrate installs LibreOffice, Node and a venv per app, so give Docker about 15 GB of free disk
for the four images and their build cache. Allow more space for saved jobs and snapshots.
The three Debian-based Dockerfiles pin a multi-platform image index. The Harbor base builds
on the locally built substrate.

## Known issues

- The images run as root. The world's sandbox needs `unshare` and mount namespaces, which it cannot
  get as an ordinary user.
- No image has a `HEALTHCHECK` instruction. The world's container gets its health check from each
  package's `environment/docker-compose.yaml` instead.
- The apt packages are not pinned to versions, so two builds on different days can install
  different package versions. The Python libraries are pinned by the `uv.lock` files.

Hardening these is planned.

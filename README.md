<p align="center">
  <img src="docs/assets/coworkerbench-banner.jpg" alt="CoworkerBench: an agent alone at a desk in a desert, and the same agent among coworkers in an office" width="820">
</p>

<h3 align="center">Evaluating AI agents as coworkers in a living organization</h3>

<p align="center">
  <a href="https://coworkerbench.mercor.com"><img src="https://img.shields.io/badge/website-coworkerbench.mercor.com-1f6feb" alt="Website"></a>
  <a href="https://arxiv.org/abs/2611.36650"><img src="https://img.shields.io/badge/paper-arXiv-b31b1b" alt="Paper"></a>
  <a href="https://coworkerbench.mercor.com/results/"><img src="https://img.shields.io/badge/%F0%9F%8F%86%20leaderboard-live-2ea44f" alt="Leaderboard"></a>
  <a href="https://coworkerbench.mercor.com/tasks/"><img src="https://img.shields.io/badge/tasks-100-0e7c66" alt="100 tasks"></a>
  <a href="https://hub.harborframework.com/datasets/mercor/coworker-bench"><img src="https://img.shields.io/badge/dataset-Harbor%20Hub-black" alt="Harbor Hub dataset"></a>
  <a href="https://huggingface.co/datasets/mercor/coworker-bench"><img src="https://img.shields.io/badge/dataset-Hugging%20Face-ffd21e" alt="Hugging Face dataset"></a>
  <br>
  <a href="RELEASE_NOTES.md"><img src="https://img.shields.io/badge/release-v1.0.0-blue" alt="Release v1.0.0"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0"></a>
  <a href=".python-version"><img src="https://img.shields.io/badge/python-3.13-3776ab" alt="Python 3.13"></a>
  <a href="https://github.com/harbor-framework/harbor"><img src="https://img.shields.io/badge/runs%20on-Harbor-black" alt="Runs on Harbor"></a>
</p>

Most benchmarks freeze the world and hand the agent a task to solve alone. CoworkerBench asks if an
agent can do a job, working with others in an organization that keeps moving.

The agent holds a seat in a simulated organization for one workday: 100 tasks across 60 occupations.
Work arrives through mail, chat and calendar in clones of workplace apps. Coworkers played by other
models answer and act on a simulated clock, and an AI judge grades the day against 566 checks. The
work is everyday work, and its difficulty comes from the people around the agent: whose approval it
needs, what it may tell a customer, and when to wait for someone else.

<p align="center">
  <img src="docs/assets/three-runs.jpg" alt="The same task run three times: fail, pass, fail" width="820">
</p>

<p align="center"><sub>One task, three runs of the same agent. Offering the advertiser a new airing is
the sales manager's call. The agent passed one run and failed two.</sub></p>

The best agent solves 68% of tasks on a single run and 50% in all of three runs. The
[leaderboard](https://coworkerbench.mercor.com/results/) has every model, and the
[paper](https://arxiv.org/abs/2611.36650) has the method and the findings. Every task,
with its checks and graded runs, is on the [website](https://coworkerbench.mercor.com/tasks/).

## Dataset

The 100 packaged tasks are on [Harbor Hub](https://hub.harborframework.com/datasets/mercor/coworker-bench)
and [Hugging Face](https://huggingface.co/datasets/mercor/coworker-bench).

Run the dataset from Harbor Hub with the Harbor CLI. The reference agent is Harbor's
`coworker-bench` agent ([harbor-framework/harbor#4507](https://github.com/harbor-framework/harbor/pull/4507)),
so no clone of this repository is needed:

```bash
harbor run -d mercor/coworker-bench -a coworker-bench -m anthropic/claude-opus-5-5
```

It is the same loop as `cb run`'s default. The task package sets its limits (`CB_*`), the coworkers
and the judge keep the package's models, and the trajectory carries the coworkers' turns in
`final_metrics.extra.coworkers`. Until that Harbor release ships, `cb run` in this repository is the
way to run the reference agent.

## Get started

This repository holds the benchmark: the 100 tasks, the world they run in, the reference agent and
the grader. Tasks run as native [Harbor](https://github.com/harbor-framework/harbor) tasks. The agent
works in real apps (mail, chat, calendar, files, spreadsheets, code), coworkers played by other
models answer and act on a simulated clock, and an AI judge grades the final state of the world.

### Quickstart

Clone this repository and run these commands from its root. Install [uv](https://docs.astral.sh/uv/)
first. It uses or downloads Python 3.13, as pinned in `.python-version`.

```bash
uv sync
alias cb="PYTHONPATH=src uv run python -m coworker_bench.cli"
cb --help
```

Set the `cb` alias again in each new shell and run it from the repo root. This example needs no
Docker or API keys:

```bash
scratch=$(mktemp -d)
cp -R examples/first-task "$scratch/"
cb check "$scratch/first-task"
cb compile "$scratch/first-task"
cb package "$scratch/first-task" --out "$scratch/packages"
cb run "$scratch/packages/first-task" --oracle --dry-run
```

Expect zero errors and two warnings from `check`. The last command prints a Harbor command
without launching a job. See the [example walkthrough](examples/README.md) to edit your task.

## What's in the repository

- `tasks/` holds 100 task sources, including their manifests and starting data.
- `packages/` holds the generated Harbor tasks. You can run one directly with `cb run`.
- [Architecture](docs/architecture.md) explains the three containers, the host-side reference
  agent, and where to find each part. The [glossary](docs/glossary.md) defines the benchmark terms.

## The command line

| command | what it does |
|---|---|
| `cb compile <task>` | Turn a task file into a world folder (`<task>/build`) |
| `cb check <task> [--level manifest\|static]` | Check a task before it runs: the task file, then (at `static`, the default) every static check |
| `cb package <task>... --out packages/` | Package tasks as Harbor tasks (`--compile` compiles first) |
| `cb run packages/<slug> [--agent A] [--model M] [-k N]` | Run a packaged task with Harbor: the reference agent by default, or another Harbor agent (`--agent`), on the task's model or `--model`, `-k` trials (`--oracle` plays the task's gold answer, when it has one) |
| `cb preflight [--model M] [--oracle]` | Probe every model a run calls, so a bad key or model name fails in seconds (`run` calls it first) |
| `cb results ~/harbor-jobs` | List each trial's verdict and reward, in every job under the folder. A trial with no reward shows as `ungraded`, with the reason |
| `cb health <task>/build --snapshot <file>` | Judge coworker run health on a finished run and write `run-health-posthoc.json` beside the snapshot. The grade is never read or changed. A refused judge pass is retried once; the judge model is the grade judge's |
| `cb gold <task> [--no-judge]` | Replay the gold leaf and every fork leaf in a booted world, grade each, and fail when the gold does not pass or a fork's verdict or failed checks differ from its `expected`. `--no-judge` needs no key and leaves the judge-graded checks unrun. It runs the task's own setup script, so run it only on tasks you trust, in a container ([how](src/coworker_bench/check/README.md#run-cb-gold)) or a throwaway VM; outside a container it needs `--i-trust-this-task` |
| `cb grade <task>/build --snapshot <file>` | Grade one final snapshot outside Harbor |
| `cb desktop <task> [--assistant]` | Play a task yourself, in the agent's seat, in a browser on this machine ([src/coworker_bench/desktop](src/coworker_bench/desktop/README.md)) |
| `cb image build [--target agent\|grader]` / `image contents --check` | Build the Harbor base image (the world's), the agent's image (`--target agent`) or the verifier's grader image (`--target grader`), or check an image's file list |

## Keys

`compile`, `package`, `results`, `gold --no-judge`, `run --dry-run` and `check` at its default level call no model and
need no key.

Every model call goes through [LiteLLM](https://docs.litellm.ai/docs/providers): the agent, the
coworkers, and the judge. Name a model the way LiteLLM does
(`anthropic/...`, `openai/...`, `fireworks_ai/...`, `gemini/...`) and set that provider's usual API
key. You need the key for each model you use, and no other.

| step | model | key it needs by default |
|---|---|---|
| `run` (a Harbor run) | the agent under test (`--model`) | `ANTHROPIC_API_KEY`, for the default Claude model |
| `run` (a Harbor run) | the coworkers (`CB_VCA_MODEL`; VCA means virtual coworker agent) | `FIREWORKS_API_KEY`, for the default DeepSeek model on Fireworks |
| `run` and `grade` | the judge (`CB_JUDGE_MODEL`) | `FIREWORKS_API_KEY`, for the default (`JUDGE_MODEL` in `src/coworker_bench/versions.py`) |
| `gold` | the judge (`CB_JUDGE_MODEL`) | `FIREWORKS_API_KEY`, for the default; `gold --no-judge` needs no key |

Pick another model and set its provider's key instead. For example, with
`CB_JUDGE_MODEL=openai/<model>` and no Fireworks key, `grade` needs only `OPENAI_API_KEY`. A missing
key is reported by name before any model call (`cb preflight` checks every model a run
uses).

For `cb run` and `cb preflight`, set `CB_MODEL_PROVIDER` to choose both the judge and the coworkers:

| Value | Model | Key |
|---|---|---|
| `fireworks` | `fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash` | `FIREWORKS_API_KEY` |
| `openrouter` | `openrouter/deepseek/deepseek-v4.1-flash` | `OPENROUTER_API_KEY` |
| `together` | `together_ai/deepseek-ai/DeepSeek-V4.1-Flash` | `TOGETHERAI_API_KEY` |
| `deepseek` | `deepseek/deepseek-flash` | `DEEPSEEK_API_KEY` |

With no provider choice and exactly one of these providers' keys set, the command prints and uses
that route. With several keys it keeps the packaged defaults and asks you to choose. Explicit
`CB_JUDGE_MODEL` and `CB_VCA_MODEL` always win for their own roles. The evaluated agent still
needs its own model and key. DeepSeek's API currently serves the newer 1017 snapshot. Provider
substitutions can move scores even when the model checkpoint is the same.

To send calls to your own gateway instead, set `ANTHROPIC_BASE_URL` (with the gateway's credential in `ANTHROPIC_API_KEY` or
`ANTHROPIC_AUTH_TOKEN`) for the judge, or
`LITELLM_PROXY_API_BASE` and `LITELLM_PROXY_API_KEY` for the agent and coworkers.

A packaged task declares every listed provider's key variables for the world and the verifier, so
a run-time `CB_VCA_MODEL` or `CB_JUDGE_MODEL` on any of those providers finds its key. Each provider
key set in the environment you run from therefore reaches both containers: set only the keys the
run needs. The reference agent's model calls run on the host, outside the containers. `cb run`
refuses a run-time model (`--model`, `CB_VCA_MODEL`, `CB_JUDGE_MODEL`) on a provider the package does
not pass keys for, before any container starts, and says to package again with that model.

The same check covers the models a package was built for. A `gemini/` model's container gets both
`GEMINI_API_KEY` and `GOOGLE_API_KEY`, and a `vertex_ai/` model's gets `VERTEXAI_PROJECT`,
`VERTEXAI_LOCATION` and `VERTEXAI_CREDENTIALS`. A Gemini or Vertex AI package made with an earlier
version of `cb package` passes fewer of them, and `run` refuses it: package it again.

A local `grade`, a Harbor run and `compile` use the same defaults: the model profile in
`src/coworker_bench/versions.py` (agent Claude Opus 5.5, coworkers and judge DeepSeek v4p1-flash).
`CB_VCA_MODEL` and `CB_JUDGE_MODEL` replace the coworkers' and the judge's model for a run, and a
grade made with another judge is not comparable with one made with the default.

## Build the images

```bash
docker build -f docker/substrate.Dockerfile -t coworker-bench-substrate:local .
cb image build
cb image build --target agent
cb image build --target grader
```

That is four images. Build them in this order, because the base image is built on the substrate. They
are tagged `coworker-bench-substrate:local`, `coworker-bench-base:local`, `coworker-bench-agent:local`
and `coworker-bench-grader:local`, the names `cb package` uses by default.

- The substrate holds the world, its apps and their libraries.
- The base image is the substrate plus the world's entrypoint. Every task's world is built on it.
- The agent image is the agent's container. It holds Python, Node, `curl` and the agent loop, and
  nothing of the world.
- The grader image holds the grader and the judge. It also holds the few world files the grader
  imports to read a run as the world does: nine coordinator files, the tool-name matcher and `world_contract`
  ([docker/README.md](docker/README.md) lists them). It holds none of the world's apps, gateway or
  coordinator runtime.

Each container of a task is built on its own image, so the agent reads nothing of the world and the
judge none of its engine. The packages in this repository use local images, so build all four before
running tasks from this checkout.

### Third-party software in the images

- The grader image installs Claude Code from npm at build time, for the AI judge. Claude Code is
  proprietary and is used under Anthropic's Commercial Terms. The `claude-agent-sdk` wheel bundles the
  same command-line tool.
- The images install Debian packages, some of them under the GPL: gcc, coreutils, git, poppler, socat
  and util-linux.
- The world and grader images install LibreOffice, which is under the MPL-2.0.

## Run a task

After the [quickstart](#quickstart), [build the four images](#build-the-images). Use Docker with
BuildKit on amd64 or arm64. Each benchmark package requests 4 CPUs and 16 GiB for the task
environment, plus 2 CPUs and 8 GiB for the verifier. Allow about 15 GB for images and build cache,
and additional space for jobs and snapshots.

Set `FIREWORKS_API_KEY` for the default judge, then score the example:

```bash
cb run "$scratch/packages/first-task" --oracle --jobs-dir "$scratch/jobs"
cb results "$scratch/jobs"
```

The oracle plays the gold solution with a scripted cast. The judge is the only model it calls.
To run a benchmark task with the reference agent, set the [keys](#keys) for the agent, simulated
coworkers and judge, then select a task from `packages/`:

```bash
cb run packages/accounts-assistant-stolen-cheque-stop
cb results ~/harbor-jobs
```

See [results](docs/results.md) for verdicts, artifacts and comparisons, or
[run your own agent](docs/your-own-agent.md) to replace the reference agent.

### Rebuild the packages

Edit the sources in `tasks/`, then rebuild from the repo root:

```bash
cb package tasks/* --out packages/ --compile --timeout 7200 --snapshot v1.0.0
```

`--timeout 7200` sets the reference loop limit to 7,200 seconds. Harbor's agent limit is separate:
the included benchmark packages set it to 7,500 seconds. Without `--timeout`, the compiler uses
each task's run defaults.

## Desktop

Play a task in the browser with the seat's mail, chat, calendar and files. The desktop runs a local
world and grades the day when you end it. See the [desktop guide](src/coworker_bench/desktop/README.md)
for setup and the optional AI assistant.

## Dataset disclaimer

All people, organizations, communications, and records in this dataset are fictional and AI-generated. Any resemblance to real persons or organizations is coincidental. References to third-party products are for realism only and do not imply affiliation with or endorsement by their owners.

## Cite

Use [CITATION.cff](CITATION.cff) to cite the benchmark. Include the repository commit and task
revision when reporting results.

## Attribution

Occupation titles and codes in the example and in the task file's `occupation` field are from the
[O*NET database](https://www.onetcenter.org/database.html) by the U.S. Department of Labor,
Employment and Training Administration (USDOL/ETA), used under the
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) license. O*NET® is a trademark of USDOL/ETA.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, the tests, and the rules a change follows.

## License

The code is under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for attributions.

# The desktop

The desktop lets you do a task yourself, as if you were the AI agent. You get a laptop in your
browser with the job's mail, chat, calendar and files. When you finish, your day is graded the same
way an agent's run is.

It runs on your own computer. Nothing is hosted, and there is no account to make.

## What you need

| what | why |
|---|---|
| [Docker](https://docs.docker.com/get-docker/), running | each day runs in a container |
| [uv](https://docs.astral.sh/uv/) | it installs Python 3.13 and this repo's libraries |
| [Node](https://nodejs.org/) 22 or later | to build the page once |
| an API key for the coworkers' model | the simulated coworkers are a model |
| an API key for the judge's model | the judge grades your day |

By default the coworkers and the judge use the same model, so one key covers both. It is the
Fireworks model named in `src/coworker_bench/versions.py`, and its key is `FIREWORKS_API_KEY`.

## Run it

All commands run from the repo root.

**1. Set up `cb`.** Follow the [quickstart](../../../README.md#quickstart).

**2. Build the world images.** Run the first two commands in
[Build the images](../../../README.md#build-the-images) to build the substrate and base.
Desktop does not launch the Harbor agent or verifier containers.

**3. Build the page, once.**

```bash
(cd src/coworker_bench/desktop/web && npm ci && npm run build)
```

**4. Set your key.**

```bash
export FIREWORKS_API_KEY=...
```

**5. Start the desktop.**

```bash
cb desktop examples/first-task
```

**6. Open http://127.0.0.1:8870/ in your browser** and pick the task.

- Starting a day takes a little while: its world has to boot.
- You can look around first. Nothing can be sent until you press **Start my day**.
- Press **End my day** when you are done. Your grade appears on the same page.
- Stop the desktop with Ctrl-C in the terminal.

To play other tasks, name their folders, or a folder that holds task folders:
`cb desktop path/to/tasks`.

## Add the AI assistant

```bash
export ANTHROPIC_API_KEY=...
cb desktop examples/first-task --assistant
```

An **Assistant** app appears on the laptop's dock. You can ask it to read, find or draft things. It
reads your apps freely. Anything it would send or change waits until you press **Approve**.

The assistant's default model is `ASSISTANT_MODEL` in `versions.py`. To use another, set
`CB_ASSISTANT_MODEL` to a LiteLLM model name (`provider/model`) and set that provider's key.

## Where your days are saved

Each day is saved in `~/cb-desktop-sessions/<task>/<session id>/` on your computer:

| file | what it holds |
|---|---|
| `task.manifest.json` | the task as it was when the day started |
| `build/` | the compiled task, and `final_snapshot.tar.gz` once the day ends |
| `boot.log` | the world's start |
| `grade.json` | the grade, as `cb grade` writes it |
| `session.json` | the task, the grade's verdict, the clock's pace, the assistant's model if there was one |
| `interactions.jsonl` | the page's clicks, keys and focus changes, with real and office time |
| `assistant.jsonl` | the assistant's conversation: each message, tool call and approval |

Nothing leaves your computer except the model calls. `interactions.jsonl` holds what you typed into
the page, so treat a day's folder as you would your own notes. To grade a saved day again:
`cb grade <day>/build --snapshot <day>/build/final_snapshot.tar.gz`.

## If something goes wrong

| what you see | what to do |
|---|---|
| `the desktop's page is not built` | run step 3 |
| `docker is not on PATH` | install Docker and start it |
| `warning: the coworkers ... cannot be called yet` | set the key the warning names, then start the desktop again |
| "The last start failed" on the page | read `boot.log` in the day's folder; most often the image from step 2 is missing or was built before this folder existed |
| `cannot listen on 127.0.0.1:8870` | another program has the port; add `--port 8871` |
| the grade says "Not graded" | the judge's key is missing or wrong; fix it and grade the saved day again with `cb grade` |

## Options

| option | what it does |
|---|---|
| `--port N` | the port on 127.0.0.1 (default 8870) |
| `--base-image NAME` | the world's image (default `coworker-bench-base:local`) |
| `--sessions-dir DIR` | where each played day is kept (default `~/cb-desktop-sessions`) |
| `--no-grade` | save each day's snapshot without grading it |
| `--assistant` | put the AI assistant on the laptop |

| model | default | change it with |
|---|---|---|
| the coworkers | `VCA_MODEL` in `versions.py` | `CB_VCA_MODEL` |
| the judge | `JUDGE_MODEL` in `versions.py` | `CB_JUDGE_MODEL` |
| the assistant | `ASSISTANT_MODEL` in `versions.py` | `CB_ASSISTANT_MODEL` |

With a LiteLLM proxy of your own (`LITELLM_PROXY_API_BASE` and `LITELLM_PROXY_API_KEY`), the
coworkers and the assistant call through it and need no provider key here.

The rest of this page is for someone changing the desktop's code.

## How a day runs

1. **Briefing.** The world is up and its clock is stopped. Reads go through; a send or a change is
   refused. A write here would happen at the opening minute for free, which no agent gets.
2. **Start my day.** Office time runs 8 times faster than real time while the person works, and
   holds still while a call is running. Calls cost no time of their own, because the running clock
   already bills the person's time.
3. **Wait** is the agent's `wait(seconds)`, **Sleep until someone pings you** is `await_next`, and
   **End my day** is `sign_off`.
4. **The end.** The world writes its final snapshot, the desktop copies it out, grades it and shows
   each check.

A page that goes quiet for 2 minutes after Start stops the clock until the person is back. A page
that goes quiet for an hour before Start closes the day unsaved.

## The assistant

The assistant is a model with the laptop's apps as tools, calling them as the person.

- It is given the person's brief, the seat's papers, the people and the drive's file titles. It is
  never given the task file, so it knows nothing of the checks or of mail that has not arrived.
- Its tools are mail, chat, the calendar, files, spreadsheets, documents and the clock's reading. It
  has no code execution, and it cannot wait, sleep or end the day.
- A read runs at once. A send or a change is held, and the person approves or declines it on the
  page before it runs.
- It makes at most 12 tool calls for one message, then answers.

A day played with the assistant is not comparable to one played without it. `session.json` records
which it was.

## How it reaches the world

- `world.py` runs one container of the world image per day and publishes no port. Every request
  runs inside the container through `docker exec`.
- Tool calls go to the gateway over loopback as the seat's actor (`link.py`).
- The world is started with `CB_WORLD_DESKTOP=1`, which adds the clock's controls
  (`environment/desktop_clock.py`). They answer only a caller inside the container, and a benchmark
  run never sets the variable.
- `server.py` listens on 127.0.0.1 only and refuses a request that names another host.

The desktop does not use `cb run`, Harbor or the agent runtime. It shares the compiler, the world
image, the coordinator and the grader with them.

## Files

| file | what it holds |
|---|---|
| `main.py` | the `cb desktop` command |
| `server.py` | the HTTP server: the page and its JSON routes |
| `session.py` | one day: the briefing, the running clock, each call, the end |
| `world.py` | the world's container |
| `link.py` | the MCP client that runs inside the world |
| `papers.py`, `brief.py` | what lies beside the laptop |
| `assistant.py` | the assistant: its brief, its tools, the approval of a write |
| `web/` | the page (React and Vite); `web/dist` is built, not committed |

## Working on the page

```bash
cd src/coworker_bench/desktop/web
npm test          # the page's unit tests
npm run dev       # the page with live reload, calling a `cb desktop` on port 8870
```

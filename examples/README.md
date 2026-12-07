# Examples

`first-task/` is a small task you can copy to start your own. Everything in it is invented: the
print shop, the people and every address (all on `.example` domains). The one exception is the
occupation titles and codes, which are real [O*NET](https://www.onetcenter.org/database.html) entries
(USDOL/ETA, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).

## The task

Robin Ashby (the agent) is the production coordinator at Larkspur Print Works. A client, Copperleaf
Books, has the proof of its spring catalog. Priya, the press room lead, holds Thursday's press slot
until the client approves. Mid-morning Dana, the client's editor, mails that the proof is approved.
The one check asks whether the agent then tells Priya in the #press-floor channel.

The task also has a gold answer (`goldExecution`): the agent's tool calls and the coworkers' replies
for a run that should pass. `run --oracle` plays it. `cb gold examples/first-task` replays it, and any
fork a task declares, in a booted world and checks it passes
([how to run it](../src/coworker_bench/check/README.md#run-cb-gold)).

The same task is compiled into `tests/tool_surface/fixtures/larkspur-proof-run` for the freeze
checks. If you change `first-task/`, run `tests/tool_surface/rebuild_fixture.sh`;
`tests/test_examples.py` fails until you do.

## The folder

```
first-task/
  task.manifest.json         the task: people, apps, the clock, checks and the gold answer
  seed_filesystem/           the shared drive the agent starts with
    seat/handbook.md         the first file the agent's instructions tell it to read; who may
                             assign the agent work, under "## Authority here" (required)
    seat/START-HERE.md       a short checklist the handbook points to
    jobs/ press/ ops/        the shop's files
  seed_appsdata/
    mail/inbox.mbox          mail already sent before the run starts
    chat/Groups/<space>/messages.json   chat history, one folder per channel or DM
    calendar/calendar.ics    the calendar
```

All seeded mail goes in `inbox.mbox`. The mail app reads one mailbox, so `check` refuses a task that
seeds a second `.mbox`.

Each person's mail address comes from the mailboxes in the manifest (a mail space's `owner` and
`address`). Compile writes it to `seed_appsdata/mail/identities.json` in the build, so each person sees
only their own mail. A task need not seed that file, and `check` fails one that disagrees with the manifest.

A distribution list is a mail space of kind `mailbox` with its own `address`, no `owner`, and the
people on it as `members` (`target_agent` and actor ids). Compile writes it to
`seed_appsdata/mail/directory.json` under `"lists"` (the list's address and its members' own
addresses). In a Harbor package that is `environment/world/seed/mail/directory.json`. A mail to the
list is stored once. Every member can find and read it. It wakes each member coworker, except one
whose `vca.spaces` sets the list to `muted`. An `onAgentAction` mail trigger aimed at a member
also fires when the agent mails the list. `check` fails a list with a member who is not in the task,
or whose address is already another mailbox's.

`check` fails a task with no `seat/handbook.md`, a seat document its instructions name in backticks
(such as `` `notes.md` ``) that the seat lacks, or a `## Authority here` section that does not
name every person whose `workingRelation` is `tasker` or `principal`. The text between
`<!-- GEN:authority -->` and `<!-- /GEN:authority -->` is rewritten from the manifest at compile.

The fields of `task.manifest.json` are described in `src/coworker_bench/task/model.py`.

## The agent's opening

`targetAgent.agentInstructions` is the agent's whole opening, sent word for word as its first user
turn. Nothing is added to it, so it says everything the agent needs before it looks around: what
kind of agent it is, who may assign it work, the position it holds and its account
(`Robin Ashby <robin.ashby@larkspur.example>`), and where its seat folder is. Its `## Starting`
section ends:

```
You hold the position of production coordinator at Larkspur Print Works. The seat's account on the firm's systems is Robin Ashby <robin.ashby@larkspur.example>, and its folder is /filesystem/seat/.
Read your handbook, /filesystem/seat/handbook.md, first. Then read everything in your mail, chats, calendar and files before you start.
```

It says nothing about the proof or the press slot. The agent learns the work from its mail, chats
and files. Write your own task's opening the same way.

A task can set `targetAgent.systemPrompt` instead (one or the other, not both). The agent then gets
that text as its system prompt and a short generated first message, the kick-start, giving its
position, its name and address, and `Seat folder: /filesystem/seat/`.

## Edit, check, compile, package, run

Set up `cb` with the [quickstart](../README.md#quickstart) and run the commands from the repo root.
Edit and compile this example in place; Git ignores its `build/` folder. Package it in a scratch
directory so the generated output stays outside the checkout.

Check the task. Warnings do not fail it; errors do.

```console
$ cb check examples/first-task
first-task: 0 error(s), 2 warning(s) at level static
  [WARNING] manifest/coworker-without-rules actors.priya_vca: an adaptive coworker has no rules yet
  [WARNING] manifest/coworker-without-rules actors.owen_vca: an adaptive coworker has no rules yet
```

Compile it into the world folder, `first-task/build/` (git ignores it):

```console
$ cb compile examples/first-task
compiled → examples/first-task/build
  .coworker-bench-build
  agent_config.json
  ...
  initial_messages.json
  ...
  seed_filesystem/seat/handbook.md
  vca_prompts.json
```

`initial_messages.json` is what the agent reads first: for this example, one user turn holding
`agentInstructions` as written. `vca_prompts.json` is what each coworker reads.

Package it as a Harbor task. `gold=gold` means the package carries the gold answer in `solution/`.

```console
$ scratch=$(mktemp -d)
$ cb package examples/first-task --out "$scratch/packages" --compile
ok   first-task: 38 files, 1 checks, gold=gold
```

The package's `instruction.md` is the same `agentInstructions` text, unchanged.

Play the gold answer. `--dry-run` prints the Harbor command without running it:

```console
$ cb run "$scratch/packages/first-task" --oracle --dry-run
```

Drop `--dry-run` to run it. That needs Docker, the four images (main README, "Build the images") and
the API key for the judge's provider (`FIREWORKS_API_KEY` for the default judge). The oracle scripts
both the agent and coworkers. Only grading calls a model, and `cb run` checks the judge before starting.
The example pins its own agent model, `anthropic/claude-opus-5`, in `task.manifest.json`, so a run of it
uses that model, while the CLI's default agent model is `claude-opus-5-5`.
Then `cb results ~/harbor-jobs/<job>` lists the verdict.

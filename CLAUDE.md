# House conventions

Human and AI reviewers check a pull request against this page. [CONTRIBUTING.md](CONTRIBUTING.md) says
how to set up, and [docs/architecture.md](docs/architecture.md) says how a run works.

## Writing code

- Fix the cause, readably. Rewriting a messy function is welcome.
- Comments say why, in plain words. Leave out what the code plainly does.
- Say what the code does now. No history: phrases such as "as before", "backward-compatible" and "keep old behaviour" fail
  `tests/test_comment_wording.py`.
- A repo path in a comment or docstring must exist. `tests/test_source_references.py` checks it.
- Keep company names, people, ticket ids and internal hosts out of code, comments, tests and docs.
- A module starts with a docstring that says what it does. Many also say what goes in and what comes out.
- Name things for what they are in the world: actor, coworker, seat, check, leaf. The
  [glossary](docs/glossary.md) lists them.
- Docs and other text people read:
  - Use plain words, and define a term the first time it matters.
  - Keep one fact per bullet and one idea per sentence. Lead with the fact.
  - Name the thing directly. Skip hedges, filler ("it is worth noting"), puffery ("robust", "pivotal")
    and "not X but Y" contrasts.
  - Give numbers with units, and copy commands and paths exactly.

## Tests

- A test's name is a sentence that states the behaviour: `test_a_forward_to_priya_fires`,
  `test_mailing_someone_else_does_not`.
- A test file opens with a docstring that states the rule it covers.
- A bug fix comes with a test that fails on the old code and passes on the fix.
- A test that needs the world's or the agent's libraries starts with `pytest.importorskip("fastmcp")`
  or `pytest.importorskip("langfuse")`. CI then runs it in that runtime's env.

## The result envelope

Every app tool answers in one shape (`apps/_shared/world_contract/world_contract/envelope.py`, built by `app_kit`):

- took effect: `{"ok": true, "data": {...}, "error": null}`. A write's `data` holds `id` and `changed`;
- refused: `{"ok": false, "data": null, "error": {"code", "message", "field"}}`, as an error result
  whose text is `Error (<code>): <message>`.

Write a tool with `@kit_tool(data=Model)` and refuse with `raise Refusal(code, message, field=...)`.
The codes are `ErrorCode`: `invalid_input`, `not_found`, `forbidden`, `conflict`, `too_large`,
`wrong_state`, `no_caller`, `unavailable` and `internal`. An `internal` message never holds a
traceback or a host path. Whether a call took effect is read only through `envelope.outcome`, never
from the text.

## Where a change goes

| change | place |
|---|---|
| the task file's fields | `src/coworker_bench/task/` |
| a check on a task before it runs | `src/coworker_bench/check/` |
| what a build holds | `src/coworker_bench/compiler/` |
| the clock, coworkers, events, who may call what | `src/coworker_bench/environment/coordinator/` |
| an app's tools | `src/coworker_bench/environment/apps/<app>/` |
| code several apps share | `src/coworker_bench/environment/apps/_shared/` (`world_contract` stays standard library only) |
| the agent loop | `src/coworker_bench/agent/` |
| the grade, run health, the judge | `src/coworker_bench/grader/` |
| the Harbor package and images | `src/coworker_bench/harbor/` |
| a default model or a pinned version | `src/coworker_bench/versions.py` |
| a library | the env that uses it, then `uv lock` in that folder |

## Checks and score changes

See [Run the tests](CONTRIBUTING.md#run-the-tests), [Checks to run before a pull request](CONTRIBUTING.md#checks-to-run-before-a-pull-request),
and [the score-change rules](CONTRIBUTING.md#rule-2-say-when-a-change-can-move-a-score).

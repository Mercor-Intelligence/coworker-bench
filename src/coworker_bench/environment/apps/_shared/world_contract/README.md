# world_contract

What the apps and the world must agree on, in one place. Standard library only.

- **`envelope`**: the result envelope an app answers with (`Envelope`: `ok`, `data`, `error`,
  with an `ErrorCode`), and `outcome(tool_name, structured, text)`, which says whether a call took
  effect, the id it wrote, and whether code that ran failed. It reads the envelope. A call recorded
  with no envelope (an archived run whose apps answered with text) is read by the text rules
  `refusal` and `failure`, so such a run grades the same.
- **`caller`**: the `caller_actor_id` argument the coordinator stamps on every call to the apps in
  `STAMPED_SERVERS`, and `is_world_actor`.
- **`ids`**: `check_id`, what a value must be to be an id.
- **`mailfmt`**: reads a mailbox the way the mail app does (`Mbox`, `header_text`).
- **`office_preview`**: the text of a Word, Excel or PowerPoint file (`office_text_from_bytes`), read
  the same way by the mail app and by `check`.

## Two import names

- An app imports it as `world_contract`, by path:
  `world-contract = { path = "../_shared/world_contract" }` in the app's `pyproject.toml`.
- The world, the grader, the compiler and `check` import it as
  `coworker_bench.environment.apps._shared.world_contract.world_contract`. That needs no install:
  `coworker_bench` is a namespace package and every runtime puts `src` on the path.

## One rule

Modules in this package import each other only relatively (`from .envelope import ...`), never as
`world_contract.<module>`. An absolute import would load a second copy under the other name.
`tests/test_world_contract_is_stdlib.py` checks this and the standard-library rule.

Keep the package under `apps/_shared/`. In the image `/app/apps` is a symlink, and a path
dependency that leaves `apps/` would resolve to the wrong place.

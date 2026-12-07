# tests

| folder or file | what it checks | runs with |
|---|---|---|
| `tool_surface/` | The freeze checks: a change did not alter what the agent sees (each app's tools and error messages, the full tool list through the gateway, and every file a short scripted day produces). See `tool_surface/README.md`. | the world's runtime, on a staged `/app` |
| `apps/` | One file per app: how it behaves when the agent and coworkers call it at the same moment. | that app's own environment |
| `apps/conformance/` | The same cases run against every app whose tools are kit tools: how it refuses, who may see what, what text it keeps, what happens when calls arrive at once. One adapter per app says what its tools are and what it does not do yet. | that app's own environment, with `--app <name>` |
| `test_app_kit.py` | The apps' shared base: calls run one at a time, files are saved whole. | the core library list |
| `test_source_references.py` | Every repo path a comment or docstring in `src/` (the apps included) names exists. | the core library list |
| `test_*.py` (the rest) | The task file, the compiler, the world's coordinator, the agent loop, the grader, the Harbor packager, and which shared packages and versions the apps install. | the core library list, or a runtime's env when the test needs a module only that runtime has (see below) |
| `fixtures/` | Inputs the tests read. See `fixtures/README.md`. | |

See [Run the tests](../CONTRIBUTING.md#run-the-tests) for commands. The top-level tests stay in
one directory so the runtime selector can find them. Start with these files by subsystem:

| Area | Tests to start with |
|---|---|
| Task schema, authoring and compiler | [task model](test_task_model.py), [checks](test_check.py), [compiler](test_compile_build_dir.py), [example](test_examples.py), [gold replay](test_gold_command.py) |
| Clock, coworkers and events | [clock steps](test_clock_steps.py), [turn retries](test_coworker_turn_retry.py), [triggers](test_trigger_fires.py), [day end](test_day_end.py) |
| Apps, tool interface and isolation | [app kit](test_app_kit.py), [tool catalogue](test_tool_catalog.py), [world isolation](test_world_isolation_config.py); per-app tests are in [apps/](apps/) and freeze tests in [tool_surface/](tool_surface/) |
| Agent loop and providers | [loop endings](test_loop_agent_day_end.py), [slow tools](test_slow_tool_call.py), [routing](test_litellm_routing.py) |
| Grading, health and results | [grader](test_grading_small.py), [faults](test_grading_faults.py), [run health](test_run_health.py), [results](test_cli_results.py) |
| Harbor, images and CLI | [package layout](test_harbor_package_layout.py), [grader image](test_harbor_grader_image.py), [preflight](test_cli_preflight.py), [CLI routes](test_cli_routes.py) |
| Desktop | [server](test_desktop_server.py), [clock](test_desktop_clock.py), [assistant](test_desktop_assistant.py) |
| Repository conventions | [doc links](test_doc_links.py), [source references](test_source_references.py), [test selection](test_which_tests.py) |

The `test` check ([CONTRIBUTING.md](../CONTRIBUTING.md#checks-to-run-before-a-pull-request)) runs the
core tests, then the tests that need a runtime's env, then each app's tests in the app's own env. A
test that needs a module only a runtime has calls `pytest.importorskip("<module>")`. A `fastmcp` test
runs in the world's env, a `langfuse` test in the agent's, and a `harbor` test in the agent's with the
pinned harbor added (`.github/scripts/which_tests.py`).
`test` fails if a test would run nowhere, including when a runtime's own step skips it for that
runtime's module.

[tool_surface/README.md](tool_surface/README.md) runs the freeze checks.

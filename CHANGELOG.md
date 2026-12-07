# Changelog

All notable changes to CoworkerBench. The format follows [Keep a Changelog](https://keepachangelog.com),
and versions follow [VERSIONING.md](VERSIONING.md). [RELEASE_NOTES.md](RELEASE_NOTES.md) says what each
release means for someone running the benchmark.

## [Unreleased]

## [1.0.0] - 2026-11-30

First public release.

### Added

- 100 tasks across 60 occupations, each one simulated workday, with their worlds, coworkers, graded
  checks and gold runs.
- 100 Harbor packages built from the tasks, one per task, in `packages/`.
- The world: clones of mail, chat, calendar, files, spreadsheets and a code sandbox, behind one
  gateway, with an orchestrator that runs the coworkers on a simulated clock.
- The reference agent, and support for any Harbor agent.
- The grader: an AI judge over the final state of the world, with quote checking, and run health that
  voids a run whose world did not behave as the task wrote.
- The `cb` command line: check, compile, package, run, results, gold, grade, health and desktop.
- The desktop: play a task yourself in the agent's seat.

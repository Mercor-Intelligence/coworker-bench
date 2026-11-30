# Versioning

CoworkerBench uses [semantic versioning](https://semver.org): `MAJOR.MINOR.PATCH`. For a benchmark,
the question a version answers is whether two scores can be compared.

| bump | when | scores |
|---|---|---|
| MAJOR (`2.0.0`) | The task set changes (tasks added, removed or replaced), or the grading changes for every task: the judge, the score, run health, or the default coworker or judge model | Not comparable with the previous major version |
| MINOR (`1.1.0`) | A fix or feature that can move scores on some tasks: a task file corrected, a world or app behaviour fixed, a new option | Comparable with care: the release notes name every task whose score can move |
| PATCH (`1.0.1`) | No run changes: docs, tooling, error messages a run never shows, packaging that builds the same tasks | Comparable |

A pull request says whether it can move a score
([CONTRIBUTING.md](CONTRIBUTING.md#rule-2-say-when-a-change-can-move-a-score)). Any "Changes scores:
yes" in a release makes it at least a MINOR release.

## Report a result

Report the release version with every score, for example `CoworkerBench v1.0.0`, and the task
revision if you ran a single task. A package records its release in `task.toml`
(`coworker_bench_snapshot`), and a build records its task revision in `orchestrator_config.json`.

## Cut a release

1. Merge the changes, and set the new version in `pyproject.toml` and `CITATION.cff`.
2. Add the version's section to [CHANGELOG.md](CHANGELOG.md) and [RELEASE_NOTES.md](RELEASE_NOTES.md).
3. Rebuild the packages with the version as their label:
   `cb package tasks/* --out packages/ --compile --timeout 7200 --snapshot v<version>`.
4. Export the tree to the public repository as one commit tagged `v<version>`.
5. Review the commit, push it with its tag, and publish a GitHub release from the tag with the
   version's release notes.

# The verifier: a separate container that grades the world's final snapshot. The grader image holds
# the grader and the judge, plus the few world files the grader imports and none of the world's apps
# or runtime; this directory carries the checks, the judge's
# brief and the seed drive. The judge reads its brief from the grader image's copy, so the one here
# replaces it.
FROM coworker-bench-grader:local
COPY . /tests/
COPY --chmod=0700 judge_instructions.md /app/src/coworker_bench/grader/judge_instructions.md

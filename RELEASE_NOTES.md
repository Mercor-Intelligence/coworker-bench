# Release notes

What each release means for someone running CoworkerBench. [CHANGELOG.md](CHANGELOG.md) lists every
change, and [VERSIONING.md](VERSIONING.md) says when scores stay comparable.

## v1.0.0 (30 November 2026)

The first public release of CoworkerBench: the benchmark behind the paper
[CoworkerBench: Evaluating AI Agents as Coworkers in a Living Organization](https://arxiv.org/abs/2611.36650).

### What is in it

- **100 tasks** across 60 occupations. Each task is one workday in a simulated organization. The tasks
  name 1,081 people, 482 of them coworkers played by models, and carry 566 graded checks.
- **100 Harbor packages**, ready to run with `cb run packages/<task>` or with Harbor directly. They are
  also published on [Harbor Hub](https://hub.harborframework.com/datasets/mercor/coworker-bench) and
  [Hugging Face](https://huggingface.co/datasets/mercor/coworker-bench).
- **The world, the reference agent and the grader**, as used for the paper's results.

### Running it

- The agent loop gets 7,200 s per task, and Harbor's agent limit is 7,500 s.
- The coworkers and the judge default to `fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash`
  ([versions.py](src/coworker_bench/versions.py)); set `FIREWORKS_API_KEY`, or change them with
  `CB_VCA_MODEL` and `CB_JUDGE_MODEL`. The [README](README.md#keys) lists every key.
- Report scores as `CoworkerBench v1.0.0`.

### Results

The paper evaluates eleven frontier models at one or two reasoning efforts, 20 configurations, three
runs per task. The best agent solves 84.0% of tasks at least once in three runs, 50.0% in all three,
and 68.2% on a single run. The [leaderboard](https://coworkerbench.mercor.com/results/) has every
model.

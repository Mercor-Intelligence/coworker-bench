# fixtures

`probe/` is a tiny world for tests: four people, a mailbox, two chat spaces and two checks.
It is not a benchmark task. `tests/test_task_model.py` compiles it, grades it with a scripted judge and
packages it for Harbor. It passes `cb check`, like every task in the repo
(`tests/test_examples.py`). To write a task of your own, start from `examples/first-task/` instead
(see `examples/README.md`).

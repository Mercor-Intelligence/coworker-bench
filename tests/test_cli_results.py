"""`cb results` lists every trial, graded or not."""

import json

from coworker_bench.cli.main import main


def _trial(job, name):
    verifier = job / name / "verifier"
    verifier.mkdir(parents=True)
    return verifier


def test_results_shows_every_trial(tmp_path, capsys):
    job = tmp_path / "job1"
    ok = _trial(job, "first-task__aaa")
    (ok / "reward.json").write_text(json.dumps({"reward": 1.0, "pass": 1.0}))
    (ok / "grade.json").write_text(json.dumps({"overall": "PASS"}))
    bad = _trial(job, "first-task__bbb")  # what test.sh `fail` leaves behind
    (bad / "grading_error.json").write_text(json.dumps({"grading_error": True, "detail": "judge down"}))
    (bad / "error.txt").write_text("judge down")
    _trial(job, "first-task__ccc")  # the verifier never wrote anything
    assert main(["results", str(tmp_path)]) == 0
    rows = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()[1:]}
    assert rows["first-task__aaa"].split()[1:] == ["PASS", "1.000"]
    assert rows["first-task__bbb"].split()[1:3] == ["ungraded", "-"]
    assert rows["first-task__bbb"].endswith("judge down")
    assert rows["first-task__ccc"].split()[1:3] == ["ungraded", "-"]
    assert "no reward.json" in rows["first-task__ccc"]


def test_results_with_no_trials_fails(tmp_path, capsys):
    assert main(["results", str(tmp_path)]) == 1
    assert "no trials under" in capsys.readouterr().err


def test_results_on_a_missing_folder_says_it_does_not_exist_yet(tmp_path, capsys):
    missing = tmp_path / "harbor-jobs"
    assert main(["results", str(missing)]) == 1
    err = capsys.readouterr().err
    assert f"{missing} does not exist yet; run cb run first" in err
    assert "no trials under" not in err


def test_one_unreadable_file_does_not_stop_the_listing(tmp_path, capsys):
    """One unreadable file must not stop the listing. A torn reward.json (JSONDecodeError) or a grade.json
    holding a list (AttributeError) must not hide the other trials.
    """
    job = tmp_path / "job1"
    ok = _trial(job, "t__good")
    (ok / "reward.json").write_text(json.dumps({"reward": 1.0}))
    (ok / "grade.json").write_text(json.dumps({"overall": "PASS"}))
    (_trial(job, "t__torn") / "reward.json").write_text('{"reward": 0.')
    odd = _trial(job, "t__odd")
    (odd / "reward.json").write_text(json.dumps({"reward": 0.0}))
    (odd / "grade.json").write_text("[]")
    assert main(["results", str(job)]) == 0
    rows = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()[1:]}
    assert rows["t__good"].split()[1:] == ["PASS", "1.000"]
    assert rows["t__torn"].split()[1:3] == ["unreadable", "-"]
    assert rows["t__odd"].split()[1:] == ["?", "0.000"]


def test_a_folder_named_verifier_inside_a_trial_is_not_a_trial(tmp_path, capsys):
    """A folder named `verifier` inside a trial must not be listed as a trial. The grader keeps the run's drive
    under the trial's own verifier/, so a drive with a qa/verifier/ folder must not show a phantom trial.
    """
    verifier = _trial(tmp_path / "job1", "first-task__aaa")
    (verifier / "reward.json").write_text(json.dumps({"reward": 1.0}))
    kept = verifier / "judge" / "snapshot" / "filesystem" / "qa" / "verifier"
    kept.mkdir(parents=True)
    for job_dir in (tmp_path / "job1", tmp_path):  # a job, and a folder of jobs
        assert main(["results", str(job_dir)]) == 0
        rows = capsys.readouterr().out.splitlines()[1:]
        assert [r.split()[0] for r in rows] == ["first-task__aaa"], rows

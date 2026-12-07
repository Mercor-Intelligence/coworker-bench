"""A snapshot that is not a gzip tar is unusable input: `health` exits 2 and `grade` exits 2 ("could not
grade"), neither with a traceback, and `grade` never exits with its FAIL code.
"""

import io
import random
import shutil
import tarfile
from pathlib import Path

import pytest

from coworker_bench.cli.main import main
from coworker_bench.compiler import compile_task


def _build(tmp_path, snapshot_bytes):
    task = tmp_path / "first-task"
    shutil.copytree(
        Path(__file__).resolve().parents[1] / "examples/first-task", task, ignore=shutil.ignore_patterns("build")
    )
    compile_task(task, validate_gold=False)
    build = task / "build"
    (build / "final_snapshot.tar.gz").write_bytes(snapshot_bytes)
    return build


def _good_tar_gz():
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        data = bytes(random.Random(1).choices(b"abcdefgh \n", k=400_000))
        info = tarfile.TarInfo("a.bin")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _truncated():
    return _good_tar_gz()[:-300]


def _garbled(seed):
    raw = bytearray(_good_tar_gz())
    start = len(raw) // 3
    raw[start : start + 20_000] = random.Random(seed).randbytes(20_000)
    return bytes(raw)


PAYLOADS = [b"junk\n", b"", _truncated(), _garbled(1), _garbled(3)]
IDS = ["junk", "empty", "truncated", "bad-deflate", "bad-crc"]


@pytest.mark.parametrize("payload", PAYLOADS, ids=IDS)
def test_health_reports_unusable_input_with_exit_2(tmp_path, payload):
    build = _build(tmp_path, payload)
    assert main(["health", str(build)]) == 2


@pytest.mark.parametrize("payload", PAYLOADS, ids=IDS)
def test_grade_exits_2_not_with_the_fail_code(tmp_path, payload):
    build = _build(tmp_path, payload)
    try:
        rc = main(["grade", str(build)])
    except Exception as e:  # noqa: BLE001
        pytest.fail(f"grade raised {type(e).__name__}: {e}")
    assert rc == 2

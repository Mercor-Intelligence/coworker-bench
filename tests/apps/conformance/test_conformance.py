"""One test for each (case, tool) the app's adapter declares. See cases.py and adapters/."""

from __future__ import annotations

import pytest
from conftest import _state

if _state:
    from cases import CASES


def pytest_generate_tests(metafunc):
    if "case" not in metafunc.fixturenames:
        return
    if not _state:
        metafunc.parametrize("case,spec", [], ids=[])
        return
    adapter = _state["adapter"]
    params = []
    for spec in adapter.tools():
        for case in CASES:
            marks = []
            if reason := spec.known_gaps.get(case.id):
                marks.append(pytest.mark.xfail(strict=True, reason=reason))
            params.append(pytest.param(case, spec, marks=marks, id=f"{spec.label or spec.name}-{case.id}"))
    metafunc.parametrize("case,spec", params)


def test_case(case, spec, h, monkeypatch):
    if skipped := case.applies(spec, h):
        pytest.skip(skipped)
    case.run(h, spec, monkeypatch)


def test_every_known_gap_names_a_case_that_applies(h):
    ids = {case.id: case for case in CASES}
    for spec in _state["adapter"].tools():
        for case_id in spec.known_gaps:
            assert case_id in ids, f"{spec.name}: {case_id} is not a case"
            assert ids[case_id].applies(spec, h) is None, (
                f"{spec.name}: {case_id} does not apply, so its gap cannot be checked"
            )

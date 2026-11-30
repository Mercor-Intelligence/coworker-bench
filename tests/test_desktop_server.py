"""The desktop's server answers only its own page: a request for another host is refused, a write must be JSON,
a file outside the built page is never served, and a route's refusal becomes its HTTP status.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from coworker_bench.desktop.main import find_tasks
from coworker_bench.desktop.server import serve, static_file
from coworker_bench.desktop.session import DesktopSession, is_read_only


@pytest.fixture
def desktop(tmp_path: Path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<p>the desktop</p>")
    (dist / "assets" / "app.js").write_text("1")
    (tmp_path / "secret.txt").write_text("not the page's")
    session = DesktopSession(find_tasks([Path("examples/first-task")]), tmp_path / "days", "no-image", "test")
    server = serve(session, 0, dist)
    port = server.server_address[1]
    # The server was told port 0, so its allowed hosts name port 0; rebuild it on the port it got.
    server.server_close()
    server = serve(session, port, dist)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def _call(url: str, *, body: dict | None = None, headers: dict | None = None) -> tuple[int, str]:
    request = urllib.request.Request(
        url, data=None if body is None else json.dumps(body).encode(), headers=headers or {}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_the_listing_shows_the_seat_and_not_the_scenario(desktop):
    status, text = _call(f"{desktop}/api/play/tasks")
    row = json.loads(text)["tasks"][0]
    assert status == 200
    assert row["task"] == "first-task" and row["name"] == "Robin Ashby"
    assert "approved" not in text  # the scenario says what the day tests


def test_a_request_naming_another_host_is_refused(desktop):
    status, _ = _call(f"{desktop}/api/play/tasks", headers={"Host": "evil.example"})
    assert status == 403


def test_a_write_that_is_not_json_is_refused(desktop):
    request = urllib.request.Request(f"{desktop}/api/play/start", data=b"task=first-task")
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=10)
    assert refused.value.code == 415


def test_a_refusal_becomes_its_status(desktop):
    status, text = _call(
        f"{desktop}/api/play/start", body={"task": "no-such"}, headers={"Content-Type": "application/json"}
    )
    assert status == 404 and json.loads(text)["detail"] == "no such task"
    status, _ = _call(
        f"{desktop}/api/play/act", body={"session": "x", "tool": "wait"}, headers={"Content-Type": "application/json"}
    )
    assert status == 409


def test_a_path_the_page_routes_gets_the_page(desktop):
    assert _call(f"{desktop}/desktop/first-task") == (200, "<p>the desktop</p>")
    assert _call(f"{desktop}/assets/app.js") == (200, "1")


def test_a_file_outside_the_built_page_is_never_served(tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (tmp_path / "secret.txt").write_text("x")
    assert static_file(dist, "/../secret.txt") is None
    (dist / "index.html").write_text("page")
    assert static_file(dist, "/../secret.txt") is None
    assert static_file(dist, "/anything/else") == (dist / "index.html").resolve()


def test_two_tasks_with_one_folder_name_are_refused(tmp_path: Path):
    for parent in ("a", "b"):
        (tmp_path / parent / "same").mkdir(parents=True)
        (tmp_path / parent / "same" / "task.manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="two tasks are named same"):
        find_tasks([tmp_path / "a", tmp_path / "b"])
    with pytest.raises(ValueError, match=r"no task\.manifest\.json"):
        find_tasks([tmp_path / "missing"])


def test_only_reads_go_through_before_the_day_starts():
    assert is_read_only("mail_server_read_mail", {"mail_id": "1"})
    assert is_read_only("calendar_server_calendar", {"request": {"action": "list"}})
    assert not is_read_only("calendar_server_calendar", {"request": {"action": "create"}})
    assert not is_read_only("mail_server_send_mail", {})
    assert not is_read_only("await_next", {})

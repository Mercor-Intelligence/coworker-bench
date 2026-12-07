"""The desktop's HTTP server: the page in the browser, and the JSON routes it calls.

It listens on 127.0.0.1 only and serves one person on this machine. A request that names another
host is refused, so a page on another site cannot reach it through a DNS name that points here, and
a write must be JSON, which a page on another site cannot send without asking first.
"""

from __future__ import annotations

import json
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from coworker_bench.desktop.session import DesktopSession

# `npm run build` in web/ writes dist/.
WEB_DIR = Path(__file__).resolve().parent / "web"
DIST_DIR = WEB_DIR / "dist"
_MAX_BODY_BYTES = 4 * 1024 * 1024
_API = "/api/play/"


def routes(session: DesktopSession) -> dict[tuple[str, str], Any]:
    """(method, name) → a function of the query or the JSON body."""
    return {
        ("GET", "tasks"): lambda q: session.listing(),
        ("GET", "state"): lambda q: session.state(q.get("session", "")),
        ("GET", "desktop"): lambda q: session.desktop(q.get("session", "")),
        ("GET", "tools"): lambda q: session.tools(q.get("session", "")),
        ("POST", "start"): lambda b: session.start(str(b.get("task", ""))),
        ("POST", "act"): lambda b: session.act(str(b.get("session", "")), b.get("tool"), b.get("args") or {}),
        ("POST", "clock"): lambda b: session.set_clock(str(b.get("session", "")), b.get("paused"), b.get("pace")),
        ("POST", "begin"): lambda b: session.begin(str(b.get("session", ""))),
        ("POST", "away"): lambda b: session.set_away(str(b.get("session", "")), bool(b.get("away"))),
        ("GET", "assistant"): lambda q: session.assistant_state(q.get("session", "")),
        ("POST", "assistant"): lambda b: session.assistant_send(str(b.get("session", "")), b.get("message")),
        ("POST", "assistant/approve"): lambda b: session.assistant_approve(
            str(b.get("session", "")), b.get("id"), b.get("approve") is True
        ),
        ("POST", "interactions"): lambda b: session.record_interactions(str(b.get("session", "")), b.get("events")),
        ("POST", "end"): lambda b: session.end(str(b.get("session", "")), grade=b.get("grade", True) is not False),
    }


def static_file(dist: Path, url_path: str) -> Path | None:
    """The file under `dist` a URL path names, or index.html for a route of the page; None if it would leave `dist`."""
    root = dist.resolve()
    wanted = (root / url_path.lstrip("/")).resolve()
    if wanted != root and root not in wanted.parents:
        return None
    if wanted.is_file():
        return wanted
    index = root / "index.html"
    return index if index.is_file() else None


def make_handler(session: DesktopSession, dist: Path, allowed_hosts: frozenset[str]) -> type[BaseHTTPRequestHandler]:
    table = routes(session)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass  # the page polls

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: Any) -> None:
            self._send(status, json.dumps(payload, default=str).encode(), "application/json")

        def _refused(self) -> bool:
            if self.headers.get("Host", "").lower() in allowed_hosts:
                return False
            self._json(HTTPStatus.FORBIDDEN, {"detail": "this desktop answers only on its own address"})
            return True

        def _answer(self, method: str, name: str, payload: dict) -> None:
            handler = table.get((method, name))
            if handler is None:
                return self._json(HTTPStatus.NOT_FOUND, {"detail": "no such route"})
            try:
                result = handler(payload)
            except Exception as e:  # noqa: BLE001 - one failed route must not take the desktop down
                return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"detail": f"{type(e).__name__}: {e}"})
            if isinstance(result, dict) and "error" in result:
                code = result.get("code")
                status = code if isinstance(code, int) and 400 <= code < 600 else HTTPStatus.BAD_REQUEST
                return self._json(status, {"detail": result.get("stderr") or result["error"]})
            self._json(HTTPStatus.OK, result)

        def do_GET(self) -> None:  # noqa: N802 - the base class's name
            if self._refused():
                return
            url = urlsplit(self.path)
            if url.path.startswith(_API):
                query = {key: values[-1] for key, values in parse_qs(url.query).items()}
                return self._answer("GET", url.path[len(_API) :], query)
            found = static_file(dist, url.path)
            if found is None:
                return self._send(
                    HTTPStatus.NOT_FOUND,
                    b"The desktop's page is not built. Run `npm ci && npm run build` in src/coworker_bench/desktop/web.",
                    "text/plain; charset=utf-8",
                )
            content_type = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
            self._send(HTTPStatus.OK, found.read_bytes(), content_type)

        def do_POST(self) -> None:  # noqa: N802 - the base class's name
            if self._refused():
                return
            url = urlsplit(self.path)
            if not url.path.startswith(_API):
                return self._json(HTTPStatus.NOT_FOUND, {"detail": "no such route"})
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                return self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"detail": "send JSON"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 <= length <= _MAX_BODY_BYTES:
                return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"detail": "the request is too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return self._json(HTTPStatus.BAD_REQUEST, {"detail": "the request is not a JSON object"})
            self._answer("POST", url.path[len(_API) :], body)

    return Handler


def serve(session: DesktopSession, port: int, dist: Path = DIST_DIR) -> ThreadingHTTPServer:
    """The server, bound to this machine only; the caller runs `serve_forever`."""
    hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(session, dist, hosts))
    server.daemon_threads = True
    return server

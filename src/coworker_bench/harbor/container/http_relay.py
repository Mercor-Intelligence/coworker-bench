"""One HTTP request, relayed for the host-side agent: runs inside the agent's container, where the
compose network reaches the world. Standard library only.

Usage: `python3 http_relay.py <base64 JSON>` or `python3 http_relay.py --payload-file <path>`.
The payload is {"method", "url", "headers", "body_b64", "timeout"}; the answer printed on stdout
is {"status", "headers", "body_b64"}. Exit codes: 0 answered (any HTTP status), 2 the request never
reached a response (transport failure), 3 the request timed out.
"""

import base64
import json
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path


def _payload() -> dict:
    argv = sys.argv[1:]
    if argv[:1] == ["--payload-file"]:
        path = Path(argv[1])
        payload = json.loads(path.read_text())
        path.unlink(missing_ok=True)
        return payload
    return json.loads(base64.b64decode(argv[0]))


def _answer(status: int, headers: dict, body: bytes) -> None:
    print(json.dumps({"status": status, "headers": dict(headers), "body_b64": base64.b64encode(body).decode()}))


def main() -> int:
    payload = _payload()
    body = base64.b64decode(payload["body_b64"]) if payload.get("body_b64") else None
    request = urllib.request.Request(
        payload["url"],
        data=body,
        headers=payload.get("headers") or {},
        method=payload.get("method", "GET"),
    )
    # The world answers only on the compose network's own address: never through a proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=payload.get("timeout") or 60) as response:
            _answer(response.status, response.headers, response.read())
        return 0
    except urllib.error.HTTPError as e:
        _answer(e.code, e.headers or {}, e.read())
        return 0
    except urllib.error.URLError as e:
        return 3 if isinstance(e.reason, (TimeoutError, socket.timeout)) else 2
    except TimeoutError:
        return 3
    except OSError:
        return 2


if __name__ == "__main__":
    sys.exit(main())

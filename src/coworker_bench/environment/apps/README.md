# apps

The apps the agent works in. Each folder is one small MCP server with its own `pyproject.toml` and
lock. The world starts each one as its own process, and the gateway puts them all behind one address.

| app | tools for | tool prefix |
|---|---|---|
| `filesystem/` | read-only browsing of the shared drive: list, search, read text and images, metadata, tree | `filesystem_server` |
| `code/` | shell commands (and Python) run in the shared drive. App data and the server code are blocked | `code_execution_server` |
| `mail/` | mail: list, read, search, send, reply, forward, attachments | `mail_server` |
| `chat/` | chat: channels, threads, reactions | `chat_server` |
| `calendar/` | calendar events and invites | `calendar_server` |
| `spreadsheets/` | Excel sheets | `sheets_server` |
| `_shared/` | code several apps share | |

The gateway serves each app under its tool prefix, and every tool the agent sees starts with it
(`mail_server_send_mail`). The prefix is set in `APP_SERVERS` in
[`src/coworker_bench/task/tool_catalog.py`](../../../../src/coworker_bench/task/tool_catalog.py), not in the
app. The name an app passes to `FastMCP(...)` in its `main.py` (`sheets-server`) is a different name.
Renaming a prefix changes every task. `tests/tool_surface/freeze.py` checks that each app's tools,
descriptions and error messages stay exactly the same.

## What a tool answers

chat, calendar, mail, filesystem, spreadsheets and code answer every call with the result envelope
([`_shared/app_kit`](_shared/app_kit/README.md)). The structured content is `{"ok": true, "data":
{...}, "error": null}` when the call took effect and `{"ok": false, "data": null, "error": {"code",
"message", "field"}}` when it did not; a call that did not take effect is also an error result. The
text the agent reads is the `data` as JSON (or, for a long read, the app's own rendering of it), or
`Error (<code>): <message>`. A write's `data` names what it wrote in `id` and says in `changed`
whether it changed anything. An image comes as an image block after the text. The world and the grader
read the envelope (`world_contract.envelope.outcome`), never the text.

## System tools

Two apps need programs that are not Python packages. The world image
(`docker/substrate.Dockerfile`) installs both; outside it you install them yourself.

- `spreadsheets/` needs LibreOffice Calc (`soffice` on `PATH`). Every save and every `read_tab`
  runs the workbook through `soffice --headless` to recalculate its formulas, and fails without it.
  `LIBREOFFICE_TIMEOUT` sets the time limit for one run in seconds (default 30). On Debian or
  Ubuntu: `apt-get install libreoffice-calc libreoffice-core`. LibreOffice reads the host's clock,
  so on a virtual world clock the app hands it each `TODAY()` and `NOW()` written as the world's
  date and time, in the world's `time_zone`, and puts the functions back in the saved formulas
  (`spreadsheets/utils/world_dates.py`). A value is calculated when the workbook is saved, so
  `TODAY()` shows the world's day at the last save.
- `code/` runs only on Linux. It needs `sandbox_fs.so`, a small C library built with gcc, at
  `/app/lib/sandbox_fs.so` (or where `SANDBOX_LIBRARY_PATH` points). The server will not start
  without it. Build it from `src/coworker_bench/environment/apps/code`:

  ```bash
  mkdir -p /app/lib && gcc -shared -fPIC -O2 -o /app/lib/sandbox_fs.so sandbox_fs.c -ldl -lpthread
  ```

  The agent's code runs on the system Python, not the app's venv. What it can import is
  `src/coworker_bench/environment/apps/code/agent-requirements.txt`, installed with `python3 -m pip install -r`.

Inside an app: `main.py` starts the server and registers the tools, `tools/` holds one file per tool,
`models/` the tools' input and output shapes, and `utils/` the helpers.

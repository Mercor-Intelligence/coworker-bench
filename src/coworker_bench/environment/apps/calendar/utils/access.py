"""Who may use which calendar.

The compiler writes each calendar's `members` list to `members.json`, keyed by calendar id (the .ics
file name without extension). When the file exists, callers need a matching rule that names them.
The caller is the coordinator's stamp on the call, and the world's own calls see every calendar.
"""

import json
from pathlib import Path

from app_kit.caller import current_actor_id, is_world_actor
from utils.path import resolve_calendar_path

MEMBERS_FILE = "members.json"


def _members() -> dict[str, list[str]] | None:
    path = Path(resolve_calendar_path("")) / MEMBERS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k).lower(): v for k, v in data.items() if isinstance(v, list)}


def can_use(calendar_id: str) -> bool:
    caller = current_actor_id()
    if caller is None or is_world_actor(caller):
        return True
    members = _members()
    return members is None or caller in members.get(calendar_id.lower(), [])

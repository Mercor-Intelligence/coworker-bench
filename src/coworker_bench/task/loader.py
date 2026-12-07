"""Load a task manifest into the task model."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from coworker_bench.task.model import Task


class ManifestError(ValueError):
    """A manifest the task model refuses; `errors()` lists pydantic's errors."""

    def __init__(self, error: ValidationError):
        self.error = error
        super().__init__(
            "manifest is not a valid task:\n"
            + "\n".join(f"  {'.'.join(map(str, e['loc']))}: {e['msg']}" for e in self.errors())
        )

    def errors(self) -> list[dict]:
        return self.error.errors()


def strip_annotations(o):
    """Recursively drop `_`-prefixed keys so the strict model sees the clean shape."""
    if isinstance(o, dict):
        return {k: strip_annotations(v) for k, v in o.items() if not k.startswith("_")}
    if isinstance(o, list):
        return [strip_annotations(x) for x in o]
    return o


def parse_manifest(raw: dict) -> Task:
    try:
        return Task.model_validate(strip_annotations(raw))
    except ValidationError as e:
        raise ManifestError(e) from e


def load_manifest(path) -> Task:
    return parse_manifest(json.loads(Path(path).read_text()))

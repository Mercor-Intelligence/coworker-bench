"""Fail when a Markdown file links to a file or folder that is not in the repo.

Checks every relative link `[text](path)` in every tracked `*.md` file, outside code blocks.
Web links, mail links and in-page anchors are not checked."""

from __future__ import annotations

import os
import re
import subprocess
import sys

LINK = re.compile(r"\]\(([^)\s]+)\)")
FENCE = re.compile(r"```.*?```", re.S)


def broken_links() -> list[tuple[str, str]]:
    files = subprocess.run(["git", "ls-files", "*.md"], capture_output=True, text=True, check=True).stdout.splitlines()
    broken = []
    for md in files:
        with open(md, encoding="utf-8", errors="replace") as f:
            text = FENCE.sub("", f.read())
        for match in LINK.finditer(text):
            target = match.group(1).split("#")[0]
            if not target or re.match(r"[a-z][a-z0-9+.-]*:", target) or target.startswith("/"):
                continue
            if not os.path.exists(os.path.normpath(os.path.join(os.path.dirname(md), target))):
                broken.append((md, match.group(1)))
    return broken


if __name__ == "__main__":
    bad = broken_links()
    for md, target in bad:
        print(f"{md}: links to {target}, which is not in the repo")
    print(f"{len(bad)} broken link(s)" if bad else "every relative link resolves")
    sys.exit(1 if bad else 0)

"""The seat: the folder of standing material a task's agent reads before it starts.

A task that ships no seat sends its agent somewhere empty, so the manifest check (`check/manifest.py`) refuses it.
"""

from __future__ import annotations

# The compiled prompt builds `/filesystem/seat/` from this, and the seed on disk must use the same spelling.
SEAT_DIR = "seat"

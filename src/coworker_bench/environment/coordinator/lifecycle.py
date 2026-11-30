"""How long a coworker turn may run, and how long the end of a run waits for one.

The compiler caps a coworker turn at TURN_TIMEOUT_SECONDS, the coordinator kills its process KILL_GRACE_SECONDS
later, and the final snapshot waits QUIESCE_TIMEOUT_SECONDS. Plain numbers only: the compiler and grader read
it in the core environment, the world in its own.
"""

from __future__ import annotations

# A `wait` runs due coworker turns inline, so it can take up to TURN_TIMEOUT_SECONDS + KILL_GRACE_SECONDS.
TURN_TIMEOUT_SECONDS = 900
# The coordinator kills a turn's process only when it overruns the turn timeout by this much.
KILL_GRACE_SECONDS = 60
# A turn and its retry share one timeout, so a whole turn ends by 900 + 60 = 960 s.
LONGEST_TURN_SECONDS = TURN_TIMEOUT_SECONDS + KILL_GRACE_SECONDS
_QUIESCE_SLACK_SECONDS = 30
# The final snapshot waits 960 + 30 = 990 s for work in flight; after the run end is written no new
# coworker turn starts (see Coordinator.closed), so at most one turn per coworker is still running.
QUIESCE_TIMEOUT_SECONDS = LONGEST_TURN_SECONDS + _QUIESCE_SLACK_SECONDS
ARCHIVE_SECONDS = 105
# Longest finalize call once it holds the lock: 990 + 105 = 1095 s.
FINALIZE_SECONDS = QUIESCE_TIMEOUT_SECONDS + ARCHIVE_SECONDS

# Recorded when a due coworker turn did not start because the run ended; run health reads it as the agent leaving, not a lost turn.
RUN_ENDED = "run_ended"

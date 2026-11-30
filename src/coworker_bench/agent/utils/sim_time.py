"""Report what one LLM turn cost to the coordinator, in the MCP `_meta` of the agent's calls.

Only the runner sees a turn's duration and token counts, for `real` and `tokens` pricing
(`src/coworker_bench/environment/coordinator/config/models.py`). Reports are cumulative and carry a
`turn_id`, so the coordinator charges each turn once.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

# Keep in step with `REPORTED_COST_KEYS` / `TURN_ID_KEY` in src/coworker_bench/environment/coordinator/middleware.py; the two do not share an import.
COMPLETION_TOKENS_KEY = "completion_tokens"
TOTAL_TOKENS_KEY = "total_tokens"
LATENCY_SECONDS_KEY = "latency_seconds"
TURN_ID_KEY = "turn_id"
TURNS_KEY = "turns"


def _count(usage: Any, name: str) -> int:
    value = getattr(usage, name, None)
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0


def turn_cost_meta(response: Any, latency_seconds: float = 0.0) -> dict[str, Any]:
    """This turn's token counts, duration, and an id to charge it once by.

    Counts come from `response.usage`, not the `UsageTracker` tail, which repeats the previous turn's
    numbers when a response has no usage. A turn with no model reports zero; absent means the call bypassed this runner.
    """
    usage = getattr(response, "usage", None)
    return {
        TURN_ID_KEY: uuid4().hex,
        COMPLETION_TOKENS_KEY: _count(usage, COMPLETION_TOKENS_KEY),
        TOTAL_TOKENS_KEY: _count(usage, TOTAL_TOKENS_KEY),
        LATENCY_SECONDS_KEY: max(float(latency_seconds), 0.0),
        TURNS_KEY: 1,
    }


class TurnCost:
    """Cost accrued per turn and flushed onto the next call that leaves the process, so locally handled turns are still priced.

    The wrapper sits on `session.call_tool`, where every harness's calls converge.
    """

    def __init__(self) -> None:
        self._pending: dict[str, float] = {
            COMPLETION_TOKENS_KEY: 0.0,
            TOTAL_TOKENS_KEY: 0.0,
            LATENCY_SECONDS_KEY: 0.0,
            TURNS_KEY: 0.0,
        }
        self._current: dict[str, Any] | None = None
        # False across a call that raised.
        self._delivered: bool = True

    def add(self, response: Any, latency_seconds: float = 0.0) -> None:
        """Record what one model turn cost."""
        turn = turn_cost_meta(response, latency_seconds)
        for key in self._pending:
            self._pending[key] += turn[key]
        if self._delivered:
            self._current = None

    def meta_for_call(self) -> dict[str, Any]:
        """The report for one outgoing call; a turn's parallel calls reuse the first one's."""
        if self._current is None:
            self._current = {
                TURN_ID_KEY: uuid4().hex,
                COMPLETION_TOKENS_KEY: 0,
                TOTAL_TOKENS_KEY: 0,
                LATENCY_SECONDS_KEY: 0.0,
                TURNS_KEY: 0,
            }
        self._current[COMPLETION_TOKENS_KEY] += int(self._pending[COMPLETION_TOKENS_KEY])
        self._current[TOTAL_TOKENS_KEY] += int(self._pending[TOTAL_TOKENS_KEY])
        self._current[LATENCY_SECONDS_KEY] += self._pending[LATENCY_SECONDS_KEY]
        self._current[TURNS_KEY] += int(self._pending[TURNS_KEY])
        for key in self._pending:
            self._pending[key] = 0.0
        self._delivered = False
        return self._current

    def delivered(self) -> None:
        """The last call's report arrived. Until then a lost call re-carries its cost under the same turn id."""
        self._delivered = True

    def reporting(self, session: Any) -> _ReportingSession:
        """The MCP session, wrapped so each call carries this turn's report."""
        return _ReportingSession(session, self)


class _ReportingSession:
    """An MCP session that stamps the turn's cost report onto every `call_tool`."""

    def __init__(self, session: Any, cost: TurnCost) -> None:
        self._session = session
        self._cost = cost

    async def call_tool(self, name: str, arguments: Any = None, **kwargs: Any) -> Any:
        # `meta_for_call` consumes the turn when evaluated, so it must be merged in, not overridden by a caller `meta`.
        meta = {**(kwargs.pop("meta", None) or {}), **self._cost.meta_for_call()}
        result = await self._session.call_tool(name=name, arguments=arguments, meta=meta, **kwargs)
        self._cost.delivered()
        return result

    def __getattr__(self, item: str) -> Any:
        return getattr(self._session, item)

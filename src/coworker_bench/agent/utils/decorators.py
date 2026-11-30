"""Retry for LLM calls. The loop charges each turn's latency, retries included, to the world's clock, so the backoff schedule changes what a turn costs."""

import asyncio
import functools
import random
import uuid
from collections.abc import Callable
from contextvars import ContextVar

from loguru import logger

# One id per logical call, shared by its retries and carried in the LiteLLM proxy headers.
llm_call_id_ctx: ContextVar[str | None] = ContextVar("llm_call_id", default=None)
llm_attempt_ctx: ContextVar[int] = ContextVar("llm_attempt", default=1)
last_llm_failure_ctx: ContextVar[Exception | None] = ContextVar("last_llm_failure", default=None)
# Tries in a row, across calls, that timed out with no answer between. One is a slow call; two mean an
# outage (error.is_provider_outage). Reset by an answer or any other failure.
llm_timeouts_in_a_row_ctx: ContextVar[int] = ContextVar("llm_timeouts_in_a_row", default=0)
# Called after each try with its failure, or None for an answer (agent/main.py, provider_state_writer).
llm_try_observer: Callable[[Exception | None], None] | None = None
llm_try_observer_ctx: ContextVar[Callable[[Exception | None], None] | None] = ContextVar(
    "llm_try_observer", default=None
)


def _observe(failure: Exception | None) -> None:
    observer = llm_try_observer_ctx.get() or llm_try_observer
    if observer is None:
        return
    try:
        observer(failure)
    except Exception as e:  # noqa: BLE001 - bookkeeping must not fail the model call
        logger.warning(f"could not record the model call's outcome: {e!r}")


def _is_response_timeout(e: Exception) -> bool:
    """LiteLLM's Timeout, told by class name so this module needs no LLM import."""
    return any(cls.__name__ in ("Timeout", "APITimeoutError") for cls in type(e).__mro__)


def with_retry(
    max_retries=3,
    base_backoff=1.5,
    jitter: float = 1.0,
    retry_on: tuple[type[Exception], ...] | None = None,
    skip_on: tuple[type[Exception], ...] | None = None,
    skip_if: Callable[[Exception], bool] | None = None,
):
    """Retry `func` up to `max_retries` times, sleeping base_backoff * 2**(attempt-1) + U(0, jitter).

    An exception in `skip_on`, matching `skip_if`, or outside `retry_on` is raised at once.
    """

    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            outer_call_id = llm_call_id_ctx.get()
            call_id = outer_call_id or uuid.uuid4().hex
            call_id_token = llm_call_id_ctx.set(call_id) if outer_call_id is None else None
            try:
                for attempt in range(1, max_retries + 1):
                    attempt_token = llm_attempt_ctx.set(attempt)
                    try:
                        result = await func(*args, **kwargs)
                        last_llm_failure_ctx.set(None)
                        llm_timeouts_in_a_row_ctx.set(0)
                        _observe(None)
                        return result
                    except Exception as e:
                        if (
                            (skip_on is not None and isinstance(e, skip_on))
                            or (skip_if is not None and skip_if(e))
                            or (retry_on is not None and not isinstance(e, retry_on))
                        ):
                            raise
                        last_llm_failure_ctx.set(e)
                        llm_timeouts_in_a_row_ctx.set(
                            llm_timeouts_in_a_row_ctx.get() + 1 if _is_response_timeout(e) else 0
                        )
                        _observe(e)
                        if attempt >= max_retries:
                            logger.error(
                                f"Error in {func.__name__}: {e!r}, after {max_retries} attempts (call_id={call_id})"
                            )
                            raise
                        delay = base_backoff * (2 ** (attempt - 1)) + (random.uniform(0, jitter) if jitter > 0 else 0)
                        logger.warning(
                            f"Error in {func.__name__}: {e!r} (call_id={call_id}, attempt={attempt}/{max_retries})"
                        )
                        await asyncio.sleep(delay)
                    finally:
                        llm_attempt_ctx.reset(attempt_token)
            finally:
                if call_id_token is not None:
                    llm_call_id_ctx.reset(call_id_token)

        return wrapper

    return decorator

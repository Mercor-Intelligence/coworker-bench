"""Error classification logic for distinguishing system errors from model errors."""

import httpx
from litellm.exceptions import (
    APIConnectionError,
    BadRequestError,
    ContextWindowExceededError,
    InternalServerError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)
from mcp import McpError

from coworker_bench.agent.models import AgentStatus
from coworker_bench.agent.utils.decorators import (
    last_llm_failure_ctx,
    llm_timeouts_in_a_row_ctx,
)
from coworker_bench.agent.utils.image_fetch import (
    AnthropicRequestImageBudgetError,
)


def is_system_error(exception: Exception) -> bool:
    """True for a transient infrastructure error (ERROR status), False for a non-retryable one such as context overflow (FAILED)."""
    if isinstance(
        exception,
        (
            RateLimitError,
            Timeout,
            ServiceUnavailableError,
            APIConnectionError,
            InternalServerError,
        ),
    ):
        return True

    if isinstance(exception, BadRequestError):
        # A rejection for what the conversation holds is the model's error; any other is configuration or infrastructure.
        return not is_model_error(exception)

    if isinstance(exception, ContextWindowExceededError):
        return False

    if isinstance(exception, ValueError):
        return False

    if isinstance(exception, RuntimeError):
        return False

    if isinstance(exception, AnthropicRequestImageBudgetError):
        return False

    if isinstance(exception, httpx.HTTPStatusError):
        return exception.response.status_code >= 500

    if isinstance(exception, (httpx.ConnectError, httpx.ReadError, httpx.WriteError)):
        return True

    # Unknown exceptions count as system errors: retrying is safer than failing for good.
    return True


# What a model API says when the conversation no longer fits the context window; shared with
# llm._is_context_window_error. Bare "token" or "context" would also match a rejected setting such as
# max_tokens, which is the harness's fault.
CONTEXT_WINDOW_MARKERS = (
    "token count exceeds",
    "context_length_exceeded",
    "context length exceeded",
    "maximum context length",
    "maximum number of tokens",
    "prompt is too long",
    "input too long",
    "input is too long",
    "exceeds the model's maximum context",
    "exceeds the context window",
    "exceed context limit",
    "context window",
    "too many tokens",
)

# A request rejected for what the conversation holds (too long, unsupported images, empty text blocks); retrying cannot help.
_MODEL_REJECTION_MARKERS = CONTEXT_WINDOW_MARKERS + (
    "is not a multimodal model",
    "does not support multimodal",
    "text content blocks must be non-empty",
    "text content blocks must contain non-whitespace text",
    "max allowed size for many-image",
    "2000 pixels",
    "exceeds 5 mb",
    "5242880",
)


# A provider refusing a tool call the model wrote ("Invalid tool call in messages ..."). Only that phrase:
# field paths and "invalid json" also appear in request-shape 400s the harness owns, and a harness fault
# must never be charged to the model. Those are stopped by llm._is_non_retriable_bad_request.
_CONTENT_REJECTION_MARKERS = ("invalid tool call",)


def is_request_rejected_for_content(exception: Exception) -> bool:
    """Whether a 400 names what the conversation holds (a tool call, a message) rather than the request's parameters or the account."""
    if not isinstance(exception, BadRequestError):
        return False
    message = str(exception).lower()
    return any(marker in message for marker in _CONTENT_REJECTION_MARKERS)


def is_model_error(exception: Exception) -> bool:
    """Whether the model itself failed: its context window is full, or the API rejected what the conversation holds.

    A dropped stream, a parse error or a wrong endpoint is not the model's doing."""
    if isinstance(exception, (ContextWindowExceededError, AnthropicRequestImageBudgetError)):
        return True
    if isinstance(exception, BadRequestError):
        message = str(exception).lower()
        if "exceeded your current quota" in message:
            return False
        return is_request_rejected_for_content(exception) or any(
            marker in message for marker in _MODEL_REJECTION_MARKERS
        )
    return False


TIMEOUTS_IN_A_ROW_FOR_OUTAGE = 2


def _timed_out_reaching_provider(exception: BaseException) -> bool:
    """Whether a Timeout came from connecting, waiting for a connection or sending the request, rather than reading the answer.

    Only a ReadTimeout, the model still working, is left out."""
    seen: set[int] = set()
    cause: BaseException | None = exception
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, (httpx.ConnectTimeout, httpx.PoolTimeout, httpx.WriteTimeout)):
            return True
        cause = cause.__cause__ or cause.__context__
    return False


def is_provider_outage(exception: Exception, timeouts_in_a_row: int | None = None) -> bool:
    """Whether a failed LLM call means the provider is down, rather than the model being slow.

    LiteLLM raises `Timeout` for every httpx timeout. It counts as the provider's when it came from
    connecting or sending, or is the second timeout in a row (`timeouts_in_a_row`, default: the retry
    ladder's count). One slow response cut off by `llm_response_timeout` is the model's own time.
    """
    if isinstance(exception, Timeout):
        if timeouts_in_a_row is None:
            timeouts_in_a_row = llm_timeouts_in_a_row_ctx.get()
        return _timed_out_reaching_provider(exception) or timeouts_in_a_row >= TIMEOUTS_IN_A_ROW_FOR_OUTAGE
    return is_system_error(exception)


def timed_out_status() -> tuple[AgentStatus, str | None]:
    """FAILED for an agent that ran out of time, ERROR when a provider outage stalled it, decided by the last failed LLM call."""
    failure = last_llm_failure_ctx.get()
    if failure is not None and is_provider_outage(failure):
        return AgentStatus.ERROR, f"timed out while LLM calls were failing: {failure!r}"
    return AgentStatus.FAILED, None


def is_fatal_mcp_error(exception: Exception) -> bool:
    """Whether the MCP session is dead and the run must end; other errors are reported to the model."""
    if isinstance(exception, McpError):
        # The MCP library reports 32600 where JSON-RPC says -32600.
        error_code = getattr(exception.error, "code", None) if hasattr(exception, "error") else None
        if error_code in (32600, -32600):
            return True

        if "Session terminated" in str(exception):
            return True

    if isinstance(exception, RuntimeError):
        error_str = str(exception)
        if "Client is not connected" in error_str:
            return True

    return False

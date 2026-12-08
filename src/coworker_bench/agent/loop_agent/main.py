"""Call the LLM and execute its tool calls until the day ends (`signed_off` or `day_complete`) or `max_text_only_turns` turns in a row have no tool call."""

import asyncio
import time
from typing import Any, Literal

from fastmcp import Client as FastMCPClient
from litellm import Choices
from litellm.exceptions import Timeout
from litellm.experimental_mcp_client import call_openai_tool, load_mcp_tools
from litellm.files.main import ModelResponse
from loguru import logger
from openai.types.chat.chat_completion_tool_param import ChatCompletionToolParam

from coworker_bench.agent.models import (
    AgentRunInput,
    AgentStatus,
    AgentTrajectoryOutput,
    LitellmAnyMessage,
    LitellmInputMessage,
    LitellmOutputMessage,
    get_msg_attr,
)
from coworker_bench.agent.utils.error import (
    is_fatal_mcp_error,
    is_model_error,
    is_provider_outage,
    timed_out_status,
)
from coworker_bench.agent.utils.llm import generate_response
from coworker_bench.agent.utils.mcp import (
    DAY_END_STATUSES,
    DAY_OVER_NOT_CALLED,
    await_tool_result,
    build_mcp_gateway_schema,
    build_mcp_transport,
    content_blocks_to_messages,
    open_mcp_session,
)
from coworker_bench.agent.utils.sim_time import TurnCost
from coworker_bench.agent.utils.usage import UsageTracker

NOT_CALLED_RUN_ENDED = "Not called: the run ended on an error earlier in this turn."


def finalize_answer(final_answer: str | None = None) -> str | None:
    logger.bind(message_type="final_answer").info(final_answer)
    return final_answer


class LoopAgent:
    """Calls the LLM and executes its tool calls until the task is complete."""

    # The name this loop is registered under (agent/registry.py), sent to the world on every call.
    HARNESS = "loop_agent"

    def __init__(self, run_input: AgentRunInput, *, httpx_client_factory=None, llm_routing: dict | None = None):
        self.trajectory_id: str = run_input.trajectory_id
        self.model: str = run_input.orchestrator_model
        self.messages: list[LitellmAnyMessage] = list(run_input.initial_messages)
        self._llm_routing = llm_routing or {}

        if run_input.mcp_gateway_url is None:
            raise ValueError("MCP gateway URL is required for loop agent")

        # With an httpx_client_factory the agent runs outside the container, and the factory's transport execs each request inside it.
        self.mcp_client = FastMCPClient(
            build_mcp_transport(
                run_input.mcp_gateway_url,
                run_input.mcp_gateway_actor_id,
                self.HARNESS,
                httpx_client_factory,
            )
            if httpx_client_factory is not None
            else build_mcp_gateway_schema(
                run_input.mcp_gateway_url,
                run_input.mcp_gateway_actor_id,
                harness=self.HARNESS,
            )
        )

        self._finalized: bool = False
        # Tools whose call in the latest turn returned a result, not an error or a timeout.
        self._answered_tools: set[str] = set()
        self.tools: list[ChatCompletionToolParam] = []

        config = run_input.agent_config_values
        self.tool_call_timeout: int = config.get("tool_call_timeout", 60)
        self.llm_response_timeout: int = config.get("llm_response_timeout", 600)
        self.max_steps: int = config.get("max_steps", 100)
        self.timeout: int = config.get("timeout", 10800)
        self.max_text_only_turns: int = config.get("max_text_only_turns", 1)
        self.final_step: dict[str, Any] | None = config.get("final_step")
        self._text_only_turns: int = 0

        self.extra_args: dict[str, Any] = run_input.orchestrator_extra_args or {}

        self.current_step: int = 0
        self.start_time: float | None = None
        self.status: AgentStatus = AgentStatus.PENDING
        self.error: str | None = None
        self.limit: Literal["step_cap", "timeout"] | None = None
        self.fault: Literal["provider", "model"] | None = None
        self.last_call_failure: str | None = None
        self._usage_tracker: UsageTracker = UsageTracker()
        # A turn that dispatches no MCP call never reaches the coordinator, so its cost is carried onto the next one (utils/sim_time.py).
        self._cost = TurnCost()

    async def _initialize_tools(self) -> None:
        async with open_mcp_session(self.mcp_client) as client:
            tools: list[ChatCompletionToolParam] = await load_mcp_tools(client.session, format="openai")  # pyright: ignore[reportAssignmentType]

        logger.bind(
            message_type="configure",
            payload=[tool.get("function").get("name") for tool in tools],
        ).info(f"Loaded {len(tools)} MCP tools")
        self.tools = tools

    async def _generate_response(self) -> ModelResponse:
        """Call the LLM; subclasses override this to swap the backend."""
        return await generate_response(
            self.model,
            self.messages,
            self.tools,
            self.llm_response_timeout,
            self.extra_args,
            trajectory_id=self.trajectory_id,
            routing=self._llm_routing,
        )

    async def step(self):
        self.current_step += 1
        self._answered_tools = set()

        # The duration `reasoning.mode == "real"` prices. It is measured here because the coordinator only
        # sees a gap between arrivals, which includes transport and any coworker turn a settle fired.
        _turn_started = time.monotonic()
        response: ModelResponse | None = None
        try:
            response = await self._generate_response()
        except Timeout as e:
            if is_provider_outage(e):
                logger.bind(message_type="response").error(f"Provider outage on response timeout: {e!r}")
                raise
            logger.bind(message_type="response").error("Response timed out, continuing with next step")
            return
        except Exception as e:
            logger.bind(message_type="response").error(f"Error generating response: {e!r}")
            raise e
        finally:
            # In a `finally` because a timed-out turn still spent the time it waited; reporting only
            # on success would make a stalled model the cheapest way to think.
            self._cost.add(response, time.monotonic() - _turn_started)

        self._usage_tracker.track(response, self.model)
        logger.debug(f"Response: {response}")

        choices = response.choices

        if not choices or not isinstance(choices[0], Choices):
            # An unusable reply counts toward `max_text_only_turns`, so a model that keeps answering nothing ends the run instead of spinning to the step cap.
            logger.bind(message_type="step").warning("LLM returned invalid/empty choices, counted as a text-only turn")
            self._text_only_turn(None)
            return

        response_message = LitellmOutputMessage.model_validate(choices[0].message)
        tool_calls = getattr(response_message, "tool_calls", None)

        if getattr(response_message, "reasoning_content", None):
            logger.bind(message_type="reasoning").info(response_message.reasoning_content)

        if getattr(response_message, "content", None) and tool_calls:
            logger.bind(message_type="response").info(response_message.content)

        if getattr(response_message, "thinking_blocks", None):
            if isinstance(response_message.thinking_blocks, list):
                for thinking_block in response_message.thinking_blocks:
                    if thinking_block.get("thinking"):
                        logger.bind(message_type="thinking").debug(thinking_block.get("thinking"))

        self.messages.append(response_message)

        if tool_calls:
            self._text_only_turns = 0
            deferred_image_messages: list[LitellmInputMessage] = []
            try:
                async with open_mcp_session(self.mcp_client) as client:
                    for tool_call in tool_calls:
                        if self._finalized:
                            # The day ended earlier in this turn; every call still needs an answer to keep the transcript well formed.
                            name = tool_call.function.name
                            logger.bind(message_type="tool_result", ref=tool_call.id, name=name).info(
                                f"Not calling {name}: the day is over"
                            )
                            self.messages.append(
                                LitellmOutputMessage(
                                    role="tool",
                                    tool_call_id=tool_call.id,
                                    name=name,
                                    content=DAY_OVER_NOT_CALLED,
                                )
                            )
                        else:
                            await self._call_tool(client, tool_call, deferred_image_messages)
                        self._tool_call_answered(tool_call)
            except BaseException as e:
                # Every tool_call needs a result, or the saved transcript is one no model API accepts.
                self._time_out_unanswered(
                    tool_calls,
                    "Tool call timed out" if isinstance(e, asyncio.CancelledError) else NOT_CALLED_RUN_ENDED,
                )
                self.messages.extend(deferred_image_messages)
                raise
            self.messages.extend(deferred_image_messages)
        else:
            self._text_only_turn(response_message.content)

    def _text_only_turn(self, content: str | None) -> None:
        """Count a turn with no tool call; end the run after `max_text_only_turns` in a row."""
        if self._text_only_turns + 1 < self.max_text_only_turns:
            self._text_only_turns += 1
            logger.bind(message_type="step").info(
                f"Text-only turn {self._text_only_turns}/{self.max_text_only_turns}, continuing"
            )
            self.messages.append(LitellmOutputMessage(role="user", content="Continue."))
            return
        if self.max_text_only_turns > 1:
            logger.bind(message_type="step").warning(
                f"Ending run after {self.max_text_only_turns} consecutive text-only turns"
            )
        self._finalized = True
        finalize_answer(content if content else "No content")

    def _time_out_unanswered(self, tool_calls: list[Any], content: str = "Tool call timed out") -> None:
        """Give each of `tool_calls` with no result yet a result saying it was not answered.

        Only results after this turn's assistant message count: an earlier turn or the coworker history can reuse the id."""
        answered = set()
        for m in reversed(self.messages):
            if get_msg_attr(m, "role") == "assistant":
                break
            if get_msg_attr(m, "role") == "tool":
                answered.add(get_msg_attr(m, "tool_call_id"))
        for tool_call in tool_calls:
            if tool_call.id in answered:
                continue
            logger.bind(ref=tool_call.id, name=tool_call.function.name, message_type="tool_result").error(
                f"Tool call {tool_call.function.name}: {content}"
            )
            self.messages.append(
                LitellmOutputMessage(
                    role="tool",
                    tool_call_id=tool_call.id,
                    name=tool_call.function.name,
                    content=content,
                )
            )

    async def _call_tool(
        self,
        client,
        tool_call,
        deferred_image_messages: list[LitellmInputMessage],
    ) -> None:
        """Run one tool call and append its result. Raises only on a fatal MCP error.

        Sets `last_call_failure` to why the call did not go through, or None."""
        name = tool_call.function.name
        self.last_call_failure = None

        tool_logger = logger.bind(
            ref=tool_call.id,
            name=name,
        )

        tool_logger.bind(message_type="tool_call", payload=tool_call.function.arguments).info(f"Calling tool {name}")

        tool_result_logger = tool_logger.bind(message_type="tool_result")

        try:
            # The wrapped session stamps this turn's cost report on the call (utils/sim_time.py).
            # `tool_call_timeout` only marks the call as slow in the log.
            call_result = await await_tool_result(
                call_openai_tool(self._cost.reporting(client.session), tool_call),
                name=name,
                slow_after=self.tool_call_timeout,
                limit=self.timeout,
            )
        except TimeoutError:
            tool_result_logger.error(f"Tool call {name} timed out")
            self.last_call_failure = "the tool call timed out"
            self.messages.append(
                LitellmOutputMessage(
                    role="tool",
                    tool_call_id=tool_call.id,
                    name=tool_call.function.name,
                    content="Tool call timed out",
                )
            )
            return
        except Exception as e:
            if is_fatal_mcp_error(e):
                tool_result_logger.error(f"Fatal MCP error, ending run: {e!r}")
                self.messages.append(
                    LitellmOutputMessage(
                        role="tool",
                        tool_call_id=tool_call.id,
                        name=tool_call.function.name,
                        content=f"Fatal error: {e}",
                    )
                )
                raise
            tool_result_logger.error(f"Error calling tool {name}: {e!r}")
            self.last_call_failure = repr(e)
            self.messages.append(
                LitellmOutputMessage(
                    role="tool",
                    tool_call_id=tool_call.id,
                    name=tool_call.function.name,
                    content=f"Error calling tool: {e!r}",
                )
            )
            return

        if not call_result.content:
            tool_result_logger.error(f"Call result for {name} is not valid: {call_result.content}")
            self.messages.append(
                LitellmOutputMessage(
                    role="tool",
                    tool_call_id=tool_call.id,
                    name=tool_call.function.name,
                    content=f"Call result is not valid, received {call_result.content}",
                )
            )
            return

        messages = content_blocks_to_messages(
            call_result.content,
            tool_call.id,
            tool_call.function.name or "unknown",
            self.model,
            deferred_image_messages=deferred_image_messages,
        )

        tool_result_logger.bind(
            payload=[result.model_dump() for result in call_result.content],
        ).info(f"Tool {name} called successfully")

        self.messages.extend(messages)
        if not call_result.isError:
            self._answered_tools.add(name)
        else:
            self.last_call_failure = (
                " ".join(getattr(block, "text", "") for block in call_result.content) or "an error result"
            )
        status = (call_result.structuredContent or {}).get("status")
        if status in DAY_END_STATUSES:
            self._finalized = True

    def _tool_call_answered(self, tool_call) -> None:
        """Hook called after each tool call the run moved past; not called after a fatal MCP error."""

    async def _final_step(self, final_step: dict[str, Any]) -> None:
        """Run the last step with only the reply tools, so a turn that owes a reply cannot end silently.

        The run finishes only if that step called one of those tools and got a result; anything else
        ends it at the step cap, so the caller knows the reply was never made.
        """
        allowed = set(final_step["tools"])
        self.tools = [t for t in self.tools if t["function"]["name"] in allowed]
        nudge = LitellmOutputMessage(role="user", content=final_step["message"])
        logger.bind(message_type="step").info(final_step["message"])
        self.messages.append(nudge)
        try:
            await self.step()
        finally:
            # History mode replays the transcript on later wakes, which must not see this nudge.
            self.messages.remove(nudge)
        self._finalized = bool(self._answered_tools & allowed)

    def _build_output(self) -> AgentTrajectoryOutput:
        return AgentTrajectoryOutput(
            messages=list(self.messages),
            status=AgentStatus(self.status),
            time_elapsed=time.time() - self.start_time if self.start_time else 0,
            usage=self._usage_tracker.to_dict(),
            error=self.error,
            limit=self.limit,
            fault=self.fault,
        )

    async def run(self) -> AgentTrajectoryOutput:
        deadline = asyncio.timeout(self.timeout)
        try:
            async with deadline:
                with logger.contextualize(model=self.model):
                    logger.bind(message_type="configure").info(f"Starting agent loop with model {self.model}")

                    await self._initialize_tools()

                    logger.bind(message_type="configure").info(
                        "\n".join(f"{m['role'].capitalize()}: {m.get('content')}" for m in self.messages)
                    )

                    logger.info("Starting agent loop")
                    self.start_time = time.time()
                    self.status = AgentStatus.RUNNING

                    for i in range(self.max_steps):
                        if self._finalized:
                            logger.info(f"Agent loop was finalized after {i + 1} steps")
                            break
                        logger.bind(message_type="step").info(f"Starting step {i + 1}")
                        if self.final_step and i == self.max_steps - 1:
                            await self._final_step(self.final_step)
                        else:
                            await self.step()

                    if not self._finalized:
                        logger.error(f"Agent loop was not finalized after {self.max_steps} steps")
                        self.status = AgentStatus.FAILED
                        self.limit = "step_cap"
                    else:
                        self.status = AgentStatus.COMPLETED

                    return self._build_output()

        except asyncio.CancelledError:
            logger.error("Agent run cancelled")
            self.status = AgentStatus.CANCELLED
            return self._build_output()

        except Exception as e:
            if deadline.expired() and not self._finalized:
                # Closing the cancelled call's session can raise its own error in place of the TimeoutError; either way time ran out.
                return self._ended_by_deadline()
            return self._ended_by_error(e)

    def _ended_by_deadline(self) -> AgentTrajectoryOutput:
        logger.error(f"Agent run timed out after {self.timeout} seconds")
        self.status, self.error = timed_out_status()
        self.limit = "timeout"
        if self.status == AgentStatus.ERROR:
            self.fault = "provider"
        return self._build_output()

    def _ended_by_error(self, e: Exception) -> AgentTrajectoryOutput:
        """Record a run an exception ended, and whose failure it was."""
        logger.error(f"Error running agent: {e!r}")
        self.error = repr(e)
        if self._finalized:
            # An error in the turn's remaining calls does not undo a day that already ended.
            self.status = AgentStatus.COMPLETED
        elif is_fatal_mcp_error(e):
            self.status = AgentStatus.ERROR
        elif is_model_error(e):
            self.status, self.fault = AgentStatus.FAILED, "model"
        elif is_provider_outage(e):
            self.status, self.fault = AgentStatus.ERROR, "provider"
        elif isinstance(e, Timeout):
            self.status, self.fault = AgentStatus.FAILED, "model"
        else:
            # Neither the provider nor the model (a dropped stream, a parse error): the run measured nothing, so it crashed.
            self.status = AgentStatus.FAILED
        return self._build_output()


async def run(
    run_input: AgentRunInput, *, httpx_client_factory=None, llm_routing: dict | None = None
) -> AgentTrajectoryOutput:
    agent = LoopAgent(run_input, httpx_client_factory=httpx_client_factory, llm_routing=llm_routing)
    return await agent.run()

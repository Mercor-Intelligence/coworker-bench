"""The chat rules: a scripted chat line or trigger the chat app would refuse or never see.

Each rule catches something that otherwise makes every run VOID or leaves an event that never fires:

  speaker-not-member  A coworker's fixed line (`say.surface`, or a `say.action` that calls a chat
                      tool) goes to a space the coworker is not a member of. The chat app refuses a
                      post, reply or reaction from outside a channel or DM.
  channel-missing     A scripted line's `action` calls a chat tool on a `channel_id` that is not a
                      declared chat space. The app answers "not found".
  agent-not-member    A trigger waits for the agent to post in a chat space the agent is not a
                      member of (`onAgentAction: {does: post, to: X}`). The agent cannot post there,
                      so the trigger never fires.

A world event (no coworker) posts as a bot and may post into any declared space, so it is checked
for the space only.
"""

from __future__ import annotations

from pathlib import Path

from coworker_bench.check import Finding
from coworker_bench.task.cast import scripted_lines
from coworker_bench.task.loader import load_manifest
from coworker_bench.task.model import Task
from coworker_bench.task.tool_catalog import app_of_tool

TARGET = "target_agent"


def _channel_of(action) -> str | None:
    """The `channel_id` a chat tool call names, or None when the action is no chat call."""
    if action is None or app_of_tool(action.tool) != "chat":
        return None
    request = action.args.get("request")
    channel = request.get("channel_id") if isinstance(request, dict) else None
    return channel if isinstance(channel, str) else None


def lint_task(task: Task) -> list[Finding]:
    """Every chat-rule finding for `task`."""
    chat = {sid: space for sid, (app_type, space) in task.comm_spaces().items() if app_type == "chat"}
    findings: list[Finding] = []
    for line in scripted_lines(task):
        action_channel = _channel_of(line.action)
        if action_channel is not None and action_channel not in chat:
            findings.append(
                Finding(
                    "chat",
                    "error",
                    "channel-missing",
                    line.id,
                    f"its action calls {line.action.tool} on channel_id {action_channel!r}, which is not a "
                    f"chat space (chat spaces: {', '.join(sorted(chat))}). The chat app would answer "
                    f"'not found' and the event would fail in every run",
                )
            )
            continue
        channel = action_channel or line.surface
        speaker = line.attributed_to
        if speaker is None or channel is None or channel not in chat:
            continue  # a world event posts as a bot; a missing surface is the manifest check's
        if speaker not in chat[channel].members:
            findings.append(
                Finding(
                    "chat",
                    "error",
                    "speaker-not-member",
                    line.id,
                    f"{speaker} says this line in {channel!r} but is not a member of it (members: "
                    f"{', '.join(chat[channel].members)}). The chat app refuses it in every run. Add "
                    f"{speaker} to the space's members, or move the line to a space they are in",
                )
            )
    triggers = [(e.id, e.trigger) for e in task.environment.events]
    triggers += [(m.id, m.trigger) for a in task.played for m in a.vca.moves]
    for where, trigger in triggers:
        wait = trigger.onAgentAction
        if wait is None or wait.does != "post" or wait.to not in chat:
            continue
        if TARGET not in chat[wait.to].members:
            findings.append(
                Finding(
                    "chat",
                    "error",
                    "agent-not-member",
                    where,
                    f"the trigger waits for the agent to post in {wait.to!r}, but the agent is not a "
                    f"member of it (members: {', '.join(chat[wait.to].members)}). The agent cannot post "
                    f"there, so this never fires. Add target_agent to the space's members",
                )
            )
    return findings


def lint_file(manifest: Path) -> list[Finding]:
    """The chat-rule findings for the task file at `manifest` (it has already passed the manifest check)."""
    return lint_task(load_manifest(manifest))

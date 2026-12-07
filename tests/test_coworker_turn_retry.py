"""A coworker turn that fails is run again, and the mail that woke it is never lost."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from envelopes import sent_summary

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.agents.models import (
    AgentConfig,
    VCAHarnessConfigEnriched,
    VirtualCoworkerAgent,
)
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.deliveries import (
    DeliveriesConfig,
    DeliverySpace,
)
from coworker_bench.environment.coordinator.events.models import InvokeAgentAction
from coworker_bench.environment.coordinator.state.store import (
    AGENT_OUTPUT_FILENAME,
    INITIAL_MESSAGES_FILENAME,
)
from coworker_bench.grader.health import lost_turns

BOB = "bob@x.com"


class World:
    """A coordinator with one coworker, Bob, and a stand-in for the coworker process."""

    def __init__(self, tmp_path, monkeypatch, outcomes: list[str], seconds: list[float] | None = None):
        self.coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
        deliveries = DeliveriesConfig(
            spaces=[DeliverySpace(id="bob-inbox", app="mail", kind="mailbox", members=["bob_vca"])],
            emails={"bob_vca": BOB},
        )
        self.config = CoordinatorConfig.model_construct(
            enabled=True,
            agents={"bob_vca": SimpleNamespace(actor_id="bob_vca")},
            deliveries=deliveries,
            checkpoints=[],
            events=[],
        )
        monkeypatch.setattr(self.coordinator.store.config, "read", lambda: self.config)
        self.outcomes = list(outcomes)  # one per turn: "ok", "fail", or "reply then fail"
        self.seconds = list(seconds or [])  # how long each turn takes on a stand-in wall clock
        self.now = 0.0
        monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: self.now), raising=False)
        self.directives: list[str] = []
        self.timeouts: list[int | None] = []  # the timeout each turn was given
        self.histories: list[list] = []  # the history each turn would be shown
        self.arrivals: list[str | None] = []  # the mail that arrived beside each turn's own line
        self.kinds: list[str] = []  # the kind of wake each turn was given
        monkeypatch.setattr(self.coordinator, "_run_vca_command", self._turn)

    async def _turn(self, vca, action, record, directive_kind="proactive", arrivals=None):
        agent_configs = self.coordinator.store.agent_configs
        self.directives.append(action.directive)
        self.arrivals.append(arrivals)
        self.kinds.append(directive_kind)
        self.timeouts.append(action.timeout_seconds)
        if self.seconds:
            self.now += self.seconds.pop(0)
        self.histories.append(agent_configs.read_vca_history("bob_vca"))
        outcome = self.outcomes.pop(0)
        # Like a real turn, even one killed at its timeout: the seed and a transcript on disk.
        run_dir = agent_configs._run_dir("bob_vca", record.run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        seed = [{"role": "system", "content": "You are Bob."}, {"role": "user", "content": action.directive}]
        (run_dir / INITIAL_MESSAGES_FILENAME).write_text(json.dumps(seed))
        reply = {"role": "assistant", "content": f"Handled. ({outcome})"}
        (run_dir / AGENT_OUTPUT_FILENAME).write_text(json.dumps({"messages": [*seed, reply]}))
        if outcome == "reply then fail":
            self._record("bob_vca", "mail_server_send_mail", "On it.", sent_summary("<r@x.com>", ["agent@x.com"]))
        record.status = "completed" if outcome == "ok" else "failed"
        record.error = None if outcome == "ok" else "Timed out after 600s"
        return record

    def _record(self, actor_id, tool_name, body, result_summary):
        return self.coordinator.store.observations.tool_calls.record(
            actor_id=actor_id,
            tool_name=tool_name,
            arguments={"input": {"to_email": BOB, "subject": "Q", "body": body}, "resolved_recipients": [BOB]},
            result_summary=result_summary,
            error=None,
        )

    def agent_mails_bob(self, body: str) -> int:
        """The agent sends Bob a mail; returns the delivery's event id sequence."""
        observation = self._record(
            "target_agent", "mail_server_send_mail", body, sent_summary("<m@x.com>", ["bob@x.com"])
        )
        self.coordinator._process_deliveries(self.config, observation)
        return observation.sequence

    def wake_bob(self, sequence: int, timeout: int = 600):
        action = InvokeAgentAction(
            action_id=f"delivery_{sequence}_bob_vca", actor_id="bob_vca", timeout_seconds=timeout
        )
        return asyncio.run(self.coordinator._run_agent_action(f"delivery:{sequence}", action))

    def run_scheduled(self, action: InvokeAgentAction):
        return asyncio.run(self.coordinator._run_agent_action("mv_say_1", action))

    def outcomes_in_timeline(self) -> list[str]:
        return [e.outcome for e in self.coordinator.store.observations.timeline.read() if e.kind == "wake_outcome"]


def test_a_failed_turn_is_run_again_with_the_same_mail(tmp_path, monkeypatch):
    """A turn's failure must not end the wake (a dispatch error that voids the run). The turn must run again
    with the same mail, and Bob must answer.
    """
    world = World(tmp_path, monkeypatch, ["fail", "ok"])
    status, _ = world.wake_bob(world.agent_mails_bob("FIRST request"))
    assert status == "completed"
    assert len(world.directives) == 2
    assert all("FIRST request" in d for d in world.directives)
    assert world.outcomes_in_timeline() == ["retried"]


def test_mail_from_a_turn_that_never_ran_rides_the_next_wake(tmp_path, monkeypatch):
    """The cursor must not move until the coworker has run. When every attempt fails, the next wake must carry
    the first mail as well as the second.
    """
    world = World(tmp_path, monkeypatch, ["fail", "fail", "ok"])
    with pytest.raises(RuntimeError):
        world.wake_bob(world.agent_mails_bob("FIRST request"))
    world.wake_bob(world.agent_mails_bob("SECOND request"))
    assert "FIRST request" in world.directives[-1]
    assert "SECOND request" in world.directives[-1]


def test_a_turn_that_replied_before_failing_is_not_run_again(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, ["reply then fail", "ok"])
    with pytest.raises(RuntimeError):
        world.wake_bob(world.agent_mails_bob("FIRST request"))
    assert len(world.directives) == 1
    world.wake_bob(world.agent_mails_bob("SECOND request"))
    assert "FIRST request" not in world.directives[-1]


def test_a_coworker_gets_to_end_its_own_turn_before_it_is_killed(tmp_path, monkeypatch):
    """The kill must come after the coworker's own deadline, so a turn that runs to its deadline can write its
    output and is not counted as failed.
    """
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    output = tmp_path / "output.json"
    monkeypatch.setattr(runtime, "get_agents_cwd", lambda: str(tmp_path))
    monkeypatch.setattr(coordinator.store.config, "read", lambda: CoordinatorConfig())
    monkeypatch.setattr(
        coordinator.store.agent_configs,
        "read_run_output",
        lambda actor_id, run_id: {"status": "completed"} if output.exists() else None,
    )
    # The coworker ends its turn a little after its own deadline (its clock starts after startup).
    script = f"import time, pathlib; time.sleep(1.5); pathlib.Path({str(output)!r}).write_text('{{}}')"
    monkeypatch.setattr(
        coordinator.store.agent_configs, "prepare_agent_run", lambda **_: ([sys.executable, "-c", script], {})
    )
    monkeypatch.setattr(coordinator.store.agent_filesystems, "filesystem_dir", lambda _: str(tmp_path))
    record = runtime.AgentRunRecord(run_id="run_x", status="running", started_at="now")
    action = InvokeAgentAction(action_id="a", actor_id="bob_vca", timeout_seconds=1)
    record = asyncio.run(coordinator._run_vca_command(SimpleNamespace(actor_id="bob_vca"), action, record))
    assert record.status == "completed", record.error


def test_a_retried_turn_does_not_see_the_failed_attempt(tmp_path, monkeypatch):
    """A retried turn must not see the failed attempt. Its transcript (the same mail, then its partial work)
    must not be replayed as history ahead of the same mail, or Bob could treat the mail as already handled.
    """
    world = World(tmp_path, monkeypatch, ["fail", "ok"])
    world.wake_bob(world.agent_mails_bob("FIRST request"))
    assert world.histories[1] == []


def test_a_wake_after_failed_attempts_does_not_see_them(tmp_path, monkeypatch):
    """A wake after failed attempts must carry the unread mail once, without the failed attempts' transcripts
    of that same mail.
    """
    world = World(tmp_path, monkeypatch, ["fail", "fail", "ok", "ok"])
    with pytest.raises(RuntimeError):
        world.wake_bob(world.agent_mails_bob("FIRST request"))
    world.wake_bob(world.agent_mails_bob("SECOND request"))
    assert world.histories[2] == []
    world.wake_bob(world.agent_mails_bob("THIRD request"))
    history = world.histories[3]
    assert len(history) == 1 and "SECOND request" in history[0][0]["content"]


def test_a_turn_that_replied_before_failing_stays_in_history(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, ["reply then fail", "ok"])
    with pytest.raises(RuntimeError):
        world.wake_bob(world.agent_mails_bob("FIRST request"))
    world.wake_bob(world.agent_mails_bob("SECOND request"))
    assert len(world.histories[1]) == 1


def test_a_retry_gets_only_the_time_the_turn_has_left(tmp_path, monkeypatch):
    """A retry must get only the time the turn has left, not a full timeout of its own. A `wait` runs the turn
    inline, so a turn that failed after 400 s and a retry of its full 480 s (plus the kill grace) would
    stretch the `wait` well past the turn's own deadline.
    """
    world = World(tmp_path, monkeypatch, ["fail", "ok"], seconds=[400, 30])
    world.wake_bob(world.agent_mails_bob("FIRST request"), timeout=480)
    assert world.timeouts == [480, 80]


def test_no_retry_when_the_turn_has_used_its_time(tmp_path, monkeypatch):
    """A turn that failed at its deadline must not run again for a second full timeout. No time is left for a
    retry, so the mail stays unread and rides the coworker's next wake.
    """
    world = World(tmp_path, monkeypatch, ["fail", "ok"], seconds=[450, 30])
    with pytest.raises(RuntimeError):
        world.wake_bob(world.agent_mails_bob("FIRST request"), timeout=480)
    assert len(world.directives) == 1
    world.wake_bob(world.agent_mails_bob("SECOND request"), timeout=480)
    assert "FIRST request" in world.directives[-1]
    assert "SECOND request" in world.directives[-1]


def test_a_turn_without_a_timeout_is_still_run(tmp_path, monkeypatch):
    """A turn with no timeout must still start, without failing on `None` plus the kill grace, so the wake is
    not lost. It runs until it ends.
    """
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    output = tmp_path / "output.json"
    monkeypatch.setattr(runtime, "get_agents_cwd", lambda: str(tmp_path))
    monkeypatch.setattr(coordinator.store.config, "read", lambda: CoordinatorConfig())
    monkeypatch.setattr(
        coordinator.store.agent_configs,
        "read_run_output",
        lambda actor_id, run_id: {"status": "completed"} if output.exists() else None,
    )
    script = f"import pathlib; pathlib.Path({str(output)!r}).write_text('{{}}')"
    monkeypatch.setattr(
        coordinator.store.agent_configs, "prepare_agent_run", lambda **_: ([sys.executable, "-c", script], {})
    )
    monkeypatch.setattr(coordinator.store.agent_filesystems, "filesystem_dir", lambda _: str(tmp_path))
    record = runtime.AgentRunRecord(run_id="run_x", status="running", started_at="now")
    action = InvokeAgentAction(action_id="a", actor_id="bob_vca")
    record = asyncio.run(coordinator._run_vca_command(SimpleNamespace(actor_id="bob_vca"), action, record))
    assert record.status == "completed", record.error


def test_the_coworker_ends_its_own_turn_by_the_turn_timeout(tmp_path):
    """The coworker's own deadline must come from the turn's timeout, not from its configured limits alone. A
    retry given 80 s must plan for 80 s, end its turn and write its output, and not be killed mid-turn after
    planning for 480 s.
    """
    store = runtime.Coordinator(root=tmp_path / "coordinator").store.agent_configs
    vca = VirtualCoworkerAgent(
        actor_id="bob_vca",
        system_prompt="{persona}",
        persona="Bob.",
        instructions="Answer mail.",
        vca_harness_config=VCAHarnessConfigEnriched(
            agent_config=AgentConfig(
                agent_config_id="loop_agent", agent_name="Bob", agent_config_values={"timeout": 480, "max_steps": 24}
            ),
            orchestrator_model="m",
        ),
    )

    def own_deadline(timeout_seconds):
        command, _ = store.prepare_agent_run(
            vca=vca,
            run_id=f"run_{timeout_seconds}",
            mcp_gateway_url="",
            filesystem_dir=str(tmp_path),
            timeout_seconds=timeout_seconds,
        )
        config = json.loads(Path(command[command.index("--agent-config") + 1]).read_text())
        return config["agent_config_values"]["timeout"]

    assert own_deadline(80) == 80
    assert own_deadline(600) == 480
    assert own_deadline(None) == 480


def _dispatch_wake(world, at_or_before):
    [wake] = world.coordinator.store.completions.pop_due(at_or_before)
    asyncio.run(world.coordinator._dispatch_completion(wake))
    return wake


def _lost(world):
    timeline = [e.model_dump(mode="json") for e in world.coordinator.store.observations.timeline.read()]
    return lost_turns(SimpleNamespace(timeline=lambda: timeline))


def test_a_turn_that_fails_twice_gets_one_more_try_after_a_back_off(tmp_path, monkeypatch):
    """After the second failure, one more try must be queued after a back-off, and only then is the run VOID.
    The mail must not be left unanswered with the run VOID straight away.
    """
    monkeypatch.setattr(runtime, "_RETRY_BACKOFF_WALL_SECONDS", 0)
    world = World(tmp_path, monkeypatch, ["fail", "fail", "ok"])
    world.coordinator.store.clock.configure("virtual", "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00")
    world.agent_mails_bob("FIRST request")
    clock = world.coordinator.store.clock
    _dispatch_wake(world, clock.now() + runtime.timedelta(hours=1))
    [retry] = world.coordinator.store.completions.read().pending
    assert retry.backoff_retry is True
    assert runtime.datetime.fromisoformat(retry.fire_at) == clock.now() + runtime.timedelta(
        seconds=runtime._RETRY_BACKOFF_SECONDS
    )
    assert _lost(world) == {"retry_never_ran": 1}  # VOID if the agent leaves before it runs

    clock.advance(runtime._RETRY_BACKOFF_SECONDS)
    asyncio.run(world.coordinator._fire_due_completions())
    assert len(world.directives) == 3
    assert "FIRST request" in world.directives[-1]
    assert _lost(world) == {}


def test_the_last_try_failing_too_loses_the_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "_RETRY_BACKOFF_WALL_SECONDS", 0)
    world = World(tmp_path, monkeypatch, ["fail", "fail", "fail", "fail"])
    world.coordinator.store.clock.configure("virtual", "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00")
    world.agent_mails_bob("FIRST request")
    clock = world.coordinator.store.clock
    _dispatch_wake(world, clock.now() + runtime.timedelta(hours=1))
    clock.advance(runtime._RETRY_BACKOFF_SECONDS)
    asyncio.run(world.coordinator._fire_due_completions())
    assert len(world.directives) == 4  # two attempts, then the last wake's two; nothing after it
    assert world.coordinator.store.completions.read().pending == []
    assert _lost(world) == {"dispatch_error": 1}


def test_a_turn_that_replied_before_failing_gets_no_last_try(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "_RETRY_BACKOFF_WALL_SECONDS", 0)
    world = World(tmp_path, monkeypatch, ["reply then fail"])
    world.coordinator.store.clock.configure("virtual", "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00")
    world.agent_mails_bob("FIRST request")
    _dispatch_wake(world, world.coordinator.store.clock.now() + runtime.timedelta(hours=1))
    assert world.coordinator.store.completions.read().pending == []
    assert _lost(world) == {"dispatch_error": 1}


def test_a_last_try_cancelled_during_its_pause_is_still_lost(tmp_path, monkeypatch):
    """The last try must not count as done once it is claimed (`completion_due`), which comes before the pause
    and the turn. A shutdown during the pause must leave the run VOID, not grade a missing reply.
    """
    world = World(tmp_path, monkeypatch, ["fail", "fail", "ok"])
    world.coordinator.store.clock.configure("virtual", "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00")
    world.agent_mails_bob("FIRST request")
    clock = world.coordinator.store.clock
    monkeypatch.setattr(runtime, "_RETRY_BACKOFF_WALL_SECONDS", 0)
    _dispatch_wake(world, clock.now() + runtime.timedelta(hours=1))
    monkeypatch.setattr(runtime, "_RETRY_BACKOFF_WALL_SECONDS", 30)  # the last try's pause
    clock.advance(runtime._RETRY_BACKOFF_SECONDS)

    async def go():
        firing = asyncio.create_task(world.coordinator._fire_due_completions())
        await asyncio.sleep(0.1)  # claimed, and now in the pause before the turn
        firing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await firing

    asyncio.run(go())
    assert len(world.directives) == 2  # the last try never ran
    # Lost once: the cancel is recorded as the last try's dispatch_error only, not also as
    # retry_never_ran, so the same unanswered turn does not show up twice.
    assert _lost(world) == {"dispatch_error": 1}


def test_a_last_try_requeued_while_its_coworker_was_busy_counts_once_it_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "_RETRY_BACKOFF_WALL_SECONDS", 0)
    world = World(tmp_path, monkeypatch, ["fail", "fail", "ok"])
    world.coordinator.store.clock.configure("virtual", "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00")
    world.agent_mails_bob("FIRST request")
    clock = world.coordinator.store.clock
    _dispatch_wake(world, clock.now() + runtime.timedelta(hours=1))
    clock.advance(runtime._RETRY_BACKOFF_SECONDS)
    with world.coordinator.store.agent_configs.lock("bob_vca"):  # Bob is mid-turn
        asyncio.run(world.coordinator._fire_due_completions())
    assert "retry_never_ran" in _lost(world)
    clock.advance(runtime._INVOCATION_REQUEUE_DELAY_SECONDS)
    asyncio.run(world.coordinator._fire_due_completions())
    assert len(world.directives) == 3
    assert _lost(world) == {}


def test_a_last_try_dropped_after_requeues_is_counted_once():
    timeline = [
        {"kind": "wake_outcome", "outcome": "retry_after_backoff", "completion_id": 1, "requeued_as": 2},
        {"kind": "wake_outcome", "outcome": "actor_locked", "completion_id": 2},
        {"kind": "wake_outcome", "outcome": "requeued", "completion_id": 2, "requeued_as": 3},
        {"kind": "wake_outcome", "outcome": "actor_locked", "completion_id": 3},
        {"kind": "wake_outcome", "outcome": "dropped_requeue_exhausted", "completion_id": 3},
    ]
    assert lost_turns(SimpleNamespace(timeline=lambda: timeline)) == {"dropped_requeue_exhausted": 1}


def test_the_last_try_pauses_once_even_when_its_coworker_is_busy(tmp_path, monkeypatch):
    """Requeuing a busy coworker's last try must not keep `backoff_retry`. The outage pause must run once, not
    again on every requeue, which could stall a `wait` by the pause times the requeue cap.
    """
    monkeypatch.setattr(runtime, "_RETRY_BACKOFF_WALL_SECONDS", 0)
    world = World(tmp_path, monkeypatch, ["fail", "fail", "ok"])
    world.coordinator.store.clock.configure("virtual", "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00")
    world.agent_mails_bob("FIRST request")
    clock = world.coordinator.store.clock
    _dispatch_wake(world, clock.now() + runtime.timedelta(hours=1))
    monkeypatch.setattr(runtime, "_RETRY_BACKOFF_WALL_SECONDS", 30)
    pauses: list[float] = []
    real_sleep = asyncio.sleep

    async def sleep(seconds, *a, **k):
        if seconds == 30:
            pauses.append(seconds)
            return
        await real_sleep(seconds, *a, **k)

    monkeypatch.setattr(runtime.asyncio, "sleep", sleep)
    clock.advance(runtime._RETRY_BACKOFF_SECONDS)
    with world.coordinator.store.agent_configs.lock("bob_vca"):  # Bob is mid-turn
        asyncio.run(world.coordinator._fire_due_completions())
        clock.advance(runtime._INVOCATION_REQUEUE_DELAY_SECONDS)
        asyncio.run(world.coordinator._fire_due_completions())
    clock.advance(runtime._INVOCATION_REQUEUE_DELAY_SECONDS)
    asyncio.run(world.coordinator._fire_due_completions())
    assert len(world.directives) == 3
    assert pauses == [30]


def test_a_last_try_cancelled_after_requeues_is_counted_once():
    timeline = [
        {"kind": "wake_outcome", "outcome": "retry_after_backoff", "completion_id": 1, "requeued_as": 2},
        {"kind": "wake_outcome", "outcome": "requeued", "completion_id": 2, "requeued_as": 3},
        {"kind": "wake_outcome", "outcome": "dispatch_error", "completion_id": 3},
    ]
    assert lost_turns(SimpleNamespace(timeline=lambda: timeline)) == {"dispatch_error": 1}


def test_a_scheduled_line_stays_whole_and_arrivals_ride_beside_it(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, ["ok"])
    world.agent_mails_bob("CROSSING mail")
    say = {"action_id": "mv_say_1", "actor_id": "bob_vca", "tool_name": "mail_server_send_mail"}
    action = InvokeAgentAction.model_validate(
        {"action_id": "mv_say_1", "actor_id": "bob_vca", "directive": "Send the 14:00 line.", "say_call": say}
    )
    world.run_scheduled(action)
    assert world.directives == ["Send the 14:00 line."]
    assert "CROSSING mail" in world.arrivals[0]
    assert world.kinds == ["exact"]


def test_arrivals_ride_every_attempt_of_a_scheduled_turn(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, ["fail", "ok"])
    world.agent_mails_bob("CROSSING mail")
    world.run_scheduled(InvokeAgentAction(action_id="mv_say_1", actor_id="bob_vca", directive="Say hi."))
    assert world.directives == ["Say hi.", "Say hi."]
    assert all("CROSSING mail" in a for a in world.arrivals)
    assert world.kinds == ["proactive", "proactive"]


def test_a_scheduled_turn_with_no_line_is_its_inbox(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, ["ok"])
    world.agent_mails_bob("CROSSING mail")
    world.run_scheduled(InvokeAgentAction(action_id="mv_say_1", actor_id="bob_vca"))
    assert "CROSSING mail" in world.directives[0]
    assert world.arrivals == [None]


def test_a_turn_is_given_the_world_time_except_a_delivery_wake(tmp_path, monkeypatch):
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    coordinator.store.clock.configure("virtual", start_time="2026-11-12T14:00:00+00:00")
    monkeypatch.setattr(coordinator.store.config, "read", lambda: CoordinatorConfig())
    seen = {}

    class Stop(Exception):
        pass

    def capture(**kw):
        seen[kw["directive_kind"]] = kw["now"]
        raise Stop

    monkeypatch.setattr(coordinator.store.agent_configs, "prepare_agent_run", capture)
    for kind in ("delivery", "exact", "proactive"):
        record = runtime.AgentRunRecord(run_id="run_x", status="running", started_at="now")
        action = InvokeAgentAction(action_id="a", actor_id="bob_vca", directive="x")
        with pytest.raises(Stop):
            asyncio.run(
                coordinator._run_vca_command(SimpleNamespace(actor_id="bob_vca"), action, record, directive_kind=kind)
            )
    assert seen["delivery"] is None
    assert str(seen["exact"]) == str(seen["proactive"]) == "2026-11-12 14:00:00+00:00"

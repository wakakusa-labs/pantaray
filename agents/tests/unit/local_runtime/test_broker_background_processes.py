"""Background bash processes driven through the broker on real sandbox helpers."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from pantaray_agents.agents.action_agent.runtime.stop_watch import (
    ActionStopRequested,
    ActionStopWatch,
)
from pantaray_agents.local_runtime.runtime.run_end import (
    cancel_action_runtime_resources,
    end_run_resources,
)
from pantaray_agents.local_runtime.tooling.brokering.broker import (
    BrokerApprovalRequiredError,
    BrokerToolOutcome,
    FinalizedBrokerPolicyError,
    apply_approval_decision,
    execute_broker_tool,
)
from pantaray_agents.local_runtime.tooling.brokering.broker_protocol import (
    BashToolArgs,
)
from pantaray_agents.local_runtime.tooling.repository.command_network_settings import (
    update_command_network_enabled,
)
from pantaray_agents.local_runtime.tooling.resources.resource_cleanup import (
    process_exists,
)
from pantaray_agents.local_runtime.tooling.sandbox import runtime_policy
from pantaray_agents.local_runtime.tooling.sandbox.process_supervisor import (
    stop_owner_processes,
)
from pantaray_agents.local_runtime.tooling.sandbox.sandbox_denial import (
    NETWORK_OFF_DENIAL_HINT,
)
from pantaray_agents.schema.agent.base import JSONValue
from pantaray_agents.tools.contract import BrokerPolicyError

from .broker_test_support import BROKER_ACTOR_PROCESS_ID, _bootstrap_runtime_db

# Bounds every broker call; none should take more than a few seconds.
WAIT_TIMEOUT_S = 20
# For a command that ends at once: the start returns at its end, so a long
# window costs nothing, and a short one fails whenever the machine pauses the
# test past it.
END_WINDOW_MS = WAIT_TIMEOUT_S * 1000
TOOL_IDS = ("bash", "read_process_output", "stop_process")
# A background start always runs under seatbelt: run_outside_sandbox is refused.
needs_seatbelt = pytest.mark.skipif(
    not Path("/usr/bin/sandbox-exec").is_file(), reason="needs macOS seatbelt"
)


@dataclass(frozen=True, slots=True)
class _Action:
    db_path: Path
    manifest_id: str
    execution_session_id: str
    workspace: Path

    async def call(
        self,
        tool_id: str,
        args: dict[str, JSONValue],
        *,
        request_id: str,
        preflight_only: bool = False,
    ) -> dict[str, JSONValue]:
        outcome = await asyncio.wait_for(
            execute_broker_tool(
                db_path=self.db_path,
                busy_timeout_ms=1_000,
                tool_id=tool_id,
                user_id="user-1",
                actor_process_id=BROKER_ACTOR_PROCESS_ID,
                manifest_id=self.manifest_id,
                execution_session_id=self.execution_session_id,
                args=args,
                tool_request_id=request_id,
                requested_at="2026-03-23T00:00:02Z",
                preflight_only=preflight_only,
            ),
            WAIT_TIMEOUT_S,
        )
        if preflight_only:
            return {}
        assert isinstance(outcome, BrokerToolOutcome)
        assert outcome.status == "success", outcome.output
        assert isinstance(outcome.output, dict)
        return outcome.output

    def audit(self, request_id: str) -> tuple[object, ...]:
        """The command audit row of the call with ``request_id``."""

        with sqlite3.connect(self.db_path) as connection:
            return connection.execute(
                "SELECT audit.terminal_outcome, audit.exit_code, audit.signal "
                "FROM command_invocation_audits AS audit "
                "JOIN tool_invocations USING (invocation_id) "
                "WHERE tool_invocations.tool_request_id = ?",
                (request_id,),
            ).fetchone()

    async def refused(
        self, tool_id: str, args: dict[str, JSONValue], *, request_id: str
    ) -> FinalizedBrokerPolicyError:
        with pytest.raises(FinalizedBrokerPolicyError) as refusal:
            await self.call(tool_id, args, request_id=request_id)
        return refusal.value


@pytest.fixture
async def action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[_Action]:
    monkeypatch.setattr(runtime_policy, "PROCESS_START_WINDOW_MS", 300)
    monkeypatch.setattr(runtime_policy, "PROCESS_STOP_GRACE_MS", 300)
    monkeypatch.setattr(runtime_policy, "PROCESS_OUTPUT_DRAIN_MS", 100)
    monkeypatch.setattr(runtime_policy, "PROCESS_STOP_REPORT_MARGIN_MS", 300)
    # Command temp dirs go under ~/Library/Caches.
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    db_path, context = _bootstrap_runtime_db(tmp_path, allowed_tool_ids=TOOL_IDS)
    update_command_network_enabled(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-1",
        command_network_enabled=False,
        now="2026-03-23T00:00:01Z",
    )
    workspace = context.workspace_path
    try:
        yield _Action(
            db_path=db_path,
            manifest_id=context.manifest_id,
            execution_session_id=context.execution_session_id,
            workspace=workspace,
        )
    finally:
        await asyncio.wait_for(
            stop_owner_processes(owner_process_id=BROKER_ACTOR_PROCESS_ID),
            WAIT_TIMEOUT_S,
        )


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(WAIT_TIMEOUT_S):
        while not condition():
            await asyncio.sleep(0.05)


# Catches: the process tools not routed to the supervisor or not registered,
# the owner not being the calling run, results outside the tools' output
# schema, a stop that leaves the command running, and refusals the model
# cannot act on because they do not name the running processes.
@needs_seatbelt
@pytest.mark.asyncio
async def test_a_background_command_is_started_read_and_stopped(
    action: _Action, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_policy, "PROCESS_RUN_LIMIT", 1)
    started = await action.call(
        "bash",
        {
            # Says it is listening only once told to, after the start returned.
            "command": "echo $$ > server.pid; while [ ! -e go ]; do sleep 0.05; done; "
            "echo listening; while :; do sleep 0.05; done",
            "run_in_background": True,
        },
        request_id="start",
    )
    assert started["status"] == "running"
    assert started["process_id"] == "p1"
    assert "listening" not in str(started["stdout"])
    assert action.audit("start") == ("running", None, None)
    pid_file = action.workspace / "server.pid"
    await _until(lambda: pid_file.exists() and bool(pid_file.read_text().strip()))
    command_pid = int(pid_file.read_text())
    (action.workspace / "go").touch()

    seen = str(started["stdout"])
    reads = 0
    while "listening" not in seen:
        reads += 1
        read = await action.call(
            "read_process_output",
            {"process_id": "p1", "wait_seconds": 0.1},
            request_id=f"read-{reads}",
        )
        assert read["status"] == "running"
        seen += str(read["stdout"])

    over_limit = await action.refused(
        "bash",
        {"command": "sleep 30", "run_in_background": True},
        request_id="second-start",
    )
    assert over_limit.code == "PROCESS_LIMIT_REACHED"
    assert "p1" in str(over_limit)

    unknown = await action.refused(
        "stop_process", {"process_id": "p9"}, request_id="stop-unknown"
    )
    assert unknown.code == "PROCESS_NOT_FOUND"
    assert "p1" in str(unknown)

    stopped = await action.call("stop_process", {"process_id": "p1"}, request_id="stop")
    assert stopped["status"] == "stopped"
    assert action.audit("start") == ("canceled", None, stopped["signal"])
    await _until(lambda: not process_exists(command_pid))
    again = await action.call(
        "stop_process", {"process_id": "p1"}, request_id="stop-again"
    )
    assert again["status"] == "stopped"


# Catches: a user's Stop that leaves the model's read waiting for its whole
# wait, and a run end that leaves the run's processes running, unaudited, or
# still held by the supervisor (with their unread output) after the run.
@needs_seatbelt
@pytest.mark.asyncio
async def test_a_stop_ends_a_waiting_read_and_the_run_end_stops_the_processes(
    action: _Action,
) -> None:
    await action.call(
        "bash",
        {
            "command": "echo $$ > server.pid; while :; do sleep 0.05; done",
            "run_in_background": True,
        },
        request_id="start",
    )
    pid_file = action.workspace / "server.pid"
    await _until(lambda: pid_file.exists() and bool(pid_file.read_text().strip()))
    command_pid = int(pid_file.read_text())
    stop_requested = asyncio.Event()
    async with ActionStopWatch(
        probe=stop_requested.is_set, poll_interval_seconds=0.05
    ) as stop_watch:
        read = asyncio.ensure_future(
            stop_watch.run(
                action.call(
                    "read_process_output",
                    {"process_id": "p1", "wait_seconds": 15},
                    request_id="read",
                )
            )
        )
        await asyncio.sleep(0.3)
        stop_requested.set()
        with pytest.raises(ActionStopRequested):
            await asyncio.wait_for(read, 5)
    # Only the read ended; stopping the process is the run end's.
    assert process_exists(command_pid)

    await asyncio.wait_for(
        cancel_action_runtime_resources(
            db_path=action.db_path,
            busy_timeout_ms=1_000,
            action_id="action-1",
            execution_session_id=action.execution_session_id,
            run_process_id=BROKER_ACTOR_PROCESS_ID,
        ),
        WAIT_TIMEOUT_S,
    )

    assert not process_exists(command_pid)
    outcome, exit_code, signal = action.audit("start")
    assert (outcome, exit_code) == ("canceled", None)
    assert signal is not None
    forgotten = await action.refused(
        "read_process_output", {"process_id": "p1"}, request_id="read-after-end"
    )
    assert forgotten.code == "PROCESS_NOT_FOUND"


# Catches: a run end whose caller is cancelled (a Stop, a tool timeout) while
# the process stop waits leaving the audit row running, its end already
# forgotten.
@needs_seatbelt
@pytest.mark.asyncio
async def test_a_cancelled_run_end_stop_still_audits_the_end(action: _Action) -> None:
    await action.call(
        "bash",
        {
            "command": "echo $$ > server.pid; trap '' TERM; "
            "while :; do sleep 0.05; done",
            "run_in_background": True,
        },
        request_id="start",
    )
    pid_file = action.workspace / "server.pid"
    await _until(lambda: pid_file.exists() and bool(pid_file.read_text().strip()))
    # The stop waits out the grace, so the cancel lands while it runs.
    stop = asyncio.ensure_future(
        end_run_resources(
            db_path=action.db_path,
            busy_timeout_ms=1_000,
            owner_process_ids=(BROKER_ACTOR_PROCESS_ID,),
        )
    )
    await asyncio.sleep(0.1)
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop

    await _until(lambda: action.audit("start")[0] == "canceled")
    assert not process_exists(int(pid_file.read_text()))


# Catches: a start cancelled (a Stop, a tool timeout) in the start window
# leaving no audit row for a command that ran, or one left running.
@needs_seatbelt
@pytest.mark.asyncio
async def test_a_start_cancelled_in_its_window_is_audited_as_canceled(
    action: _Action, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_policy, "PROCESS_START_WINDOW_MS", 10_000)
    start = asyncio.ensure_future(
        action.call(
            "bash",
            {
                "command": "echo $$ > server.pid; while :; do sleep 0.05; done",
                "run_in_background": True,
            },
            request_id="start",
        )
    )
    pid_file = action.workspace / "server.pid"
    await _until(lambda: pid_file.exists() and bool(pid_file.read_text().strip()))
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start

    await _until(lambda: not process_exists(int(pid_file.read_text())))
    assert action.audit("start") == ("canceled", None, None)


# Catches: a command that ends at once being reported as running, or its
# output lost, when it ends within the start window, and its own failure
# called a sandbox block.
@needs_seatbelt
@pytest.mark.asyncio
async def test_a_command_that_ends_in_the_start_window_returns_its_end(
    action: _Action, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_policy, "PROCESS_START_WINDOW_MS", END_WINDOW_MS)
    ended = await action.call(
        "bash",
        {"command": "echo port in use >&2; exit 3", "run_in_background": True},
        request_id="start",
    )
    assert ended["status"] == "exited"
    assert ended["exit_code"] == 3
    assert ended["stderr"] == "port in use\n"
    assert action.audit("start") == ("exited", 3, None)
    assert "llm_feedback" not in ended


# Catches: a dev server that cannot listen because the network setting is off
# ending with no hint, so the model cannot tell the setting blocked it.
@needs_seatbelt
@pytest.mark.asyncio
async def test_a_background_command_blocked_by_the_network_setting_gets_the_hint(
    action: _Action, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_policy, "PROCESS_START_WINDOW_MS", END_WINDOW_MS)
    # Node's error under the network-off profile, as the real helper showed it.
    stderr = "Error: listen EPERM: operation not permitted 127.0.0.1:62606"
    ended = await action.call(
        "bash",
        {"command": f"echo '{stderr}' >&2; exit 1", "run_in_background": True},
        request_id="start",
    )

    assert ended["status"] == "exited"
    assert ended["llm_feedback"] == NETWORK_OFF_DENIAL_HINT


# Catches: run_in_background left out of the approval summary, which would let
# the user's approval of a call in the foreground start it left running.
@pytest.mark.asyncio
async def test_a_foreground_approval_does_not_approve_a_background_run(
    action: _Action,
) -> None:
    args: dict[str, JSONValue] = {
        "command": "gh auth status",
        "use_login_environment": True,
        "justification": "Check the pull request with your GitHub account.",
    }
    with pytest.raises(BrokerApprovalRequiredError) as approval:
        await action.call("bash", args, request_id="login", preflight_only=True)
    apply_approval_decision(
        db_path=action.db_path,
        busy_timeout_ms=1_000,
        tool_request_id="login",
        user_id="user-1",
        action_id="action-1",
        approval_session_id=approval.value.approval_session_id,
        decision="approved_once",
        decided_at="2026-03-23T00:00:03Z",
    )
    with pytest.raises(BrokerPolicyError, match="does not match"):
        await action.call(
            "bash", {**args, "run_in_background": True}, request_id="login"
        )


# Catches: a process left running with the user's full permissions.
def test_a_background_run_outside_the_sandbox_is_refused() -> None:
    with pytest.raises(ValueError, match="run_in_background cannot be combined"):
        BashToolArgs.model_validate(
            {
                "command": "npm run dev",
                "run_in_background": True,
                "run_outside_sandbox": True,
                "justification": "Start the dev server.",
            }
        )

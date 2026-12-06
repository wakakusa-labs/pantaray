from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import stat
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from tests.unit.agents.action_agent.fixtures import create_state_token_sink
from tests.unit.local_runtime.action_seed import insert_agent_action

from pantaray_agents.agents.action_agent.runtime.checkpoint import (
    build_runtime_state_checkpoint,
    restore_runtime_state_checkpoint,
)
from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.shared import (
    FinalizedToolExecutionError,
    ToolCompletionAuditPersistenceError,
    ToolExecutionResult,
    UnprojectedToolExecutionResult,
)
from pantaray_agents.agents.action_agent.runtime.handlers.tools import (
    ToolValidationError,
    run_tool,
)
from pantaray_agents.agents.action_agent.runtime.state import create_initial_state
from pantaray_agents.agents.action_agent.services.token_accounting_service import (
    ActionTokenAccountingService,
    StateTokenSink,
    TokenAccountingDeps,
)
from pantaray_agents.agents.action_agent.tools import (
    APPLY_PATCH_TOOL,
    BASH_TOOL,
    MEMORY_SQL_TOOL,
    READ_TOOL,
    THINKING_TOOL,
    WRITE_SESSION_MEMORY_TOOL,
)
from pantaray_agents.agents.core import CountingSink, LlmUsage, TokenBudgetExceeded
from pantaray_agents.application.action.ports import ActionStepEventPersistenceError
from pantaray_agents.local_runtime.storage.migrations import (
    apply_migrations,
    load_default_migrations,
)
from pantaray_agents.local_runtime.tooling.bootstrap import (
    bootstrap_local_tooling_catalog,
    ensure_action_scratch_execution_context,
)
from pantaray_agents.local_runtime.tooling.brokering.broker_outcome import (
    UnprojectedBrokerToolOutcome,
)
from pantaray_agents.local_runtime.tooling.resources.tool_invocation_recovery import (
    cancel_inflight_tool_invocation,
)
from pantaray_agents.local_runtime.tooling.sandbox.runtime_policy import (
    BrokerLocalBudget,
    RuntimeBudgetResolution,
    SandboxLaunchBudget,
)
from pantaray_agents.local_runtime.tooling.tool_result_finalization import (
    FinalizedToolOutput,
    ToolCallCanceled,
)
from pantaray_agents.local_runtime.tooling.tool_result_validation import (
    ToolOutputValidationError,
)
from pantaray_agents.schema.action_conversation import ActionStepEventData
from pantaray_agents.schema.agent.base import AgentError
from pantaray_agents.schema.repositories.repository import RepositoryErrorKind
from pantaray_agents.utils.trace_context import TraceContextManager
from pantaray_llm.errors import LlmProxyExecutionError


@pytest.fixture(autouse=True)
def _action_process_trace() -> Iterator[None]:
    with TraceContextManager(extra={"process_id": "action-process-1"}):
        yield


def _insert_test_action(
    *, db_path: Path, user_id: str, action_id: str, created_at: str
) -> None:
    insert_agent_action(
        db_path=db_path,
        user_id=user_id,
        action_id=action_id,
        created_at=created_at,
    )
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """INSERT INTO processes(process_id,user_id,kind,status,action_id,
               started_at,updated_at,heartbeat_at,next_event_seq)
               VALUES ('action-process-1',?,'action','running',?,?,?,?,1)""",
            (user_id, action_id, created_at, created_at, created_at),
        )


def _base_state() -> dict:
    return create_initial_state(
        user_id="user-123",
        suggestion_id="sug-123",
        action_id="act-123",
        started_at="2025-01-01T00:00:00Z",
        max_steps=10,
        max_tool_steps=10,
        token_budget=None,
    )


def _session_memory_args() -> dict:
    return {"content": "# Notes\n\n- the build uses uv\n"}


def _runtime() -> MagicMock:
    runtime = MagicMock()
    runtime.emit_action_step = AsyncMock()
    runtime.services = SimpleNamespace(token_accounting=MagicMock())
    return runtime


def _install_local_runtime_context(
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    allowed_tool_ids: tuple[str, ...],
) -> dict:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )
    bootstrap_local_tooling_catalog(db_path=db_path, busy_timeout_ms=1_000)
    _insert_test_action(
        db_path=db_path,
        user_id="user-123",
        action_id="act-123",
        created_at="2025-01-01T00:00:00Z",
    )
    context = ensure_action_scratch_execution_context(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-123",
        action_id="act-123",
        started_at="2025-01-01T00:00:00Z",
        allowed_tool_ids=allowed_tool_ids,
    )
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")
    state = _base_state()
    state["manifest_id"] = context.manifest_id
    state["execution_session_id"] = context.execution_session_id
    state["execution_network_policy"] = context.network_policy
    state["action_temp_dir"] = str(context.action_temp_dir)
    state["app_runtime_python"] = str(context.app_runtime_python)
    return state


@pytest.mark.asyncio
async def test_processing_event_failure_survives_invocation_cleanup_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime = _runtime()
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    event_error = ActionStepEventPersistenceError(
        event=ActionStepEventData(
            action_id="act-123",
            process_id="process-1",
            step_kind="tool",
            step_id="step-1",
            step_number=1,
            tool_id=WRITE_SESSION_MEMORY_TOOL.tool_id,
            label=WRITE_SESSION_MEMORY_TOOL.name,
            status="processing",
            started_at="2025-01-01T00:00:00Z",
            completed_at=None,
        ),
        error_kind=RepositoryErrorKind.TRANSIENT,
        retryable=True,
    )
    runtime.emit_action_step.side_effect = event_error
    cleanup_error = ToolCompletionAuditPersistenceError(
        tool_id=WRITE_SESSION_MEMORY_TOOL.tool_id,
        tool_invocation_id="invocation-1",
    )
    finalize_invocation = MagicMock(side_effect=cleanup_error)
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime."
        "execution.finalize_action_tool_invocation",
        finalize_invocation,
    )

    with pytest.raises(ActionStepEventPersistenceError) as caught:
        await run_tool(
            MagicMock(),
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=runtime,
            step_number=1,
            actor="supervisor",
            step_id="step-1",
        )

    assert caught.value is event_error
    finalize_invocation.assert_called_once()


@pytest.mark.asyncio
async def test_run_tool_classifies_completion_audit_persistence_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    agent = MagicMock()
    runtime = _runtime()
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )

    def fail_completion_audit(**_kwargs) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime."
        "finalization_boundary.finalize_local_tool_result",
        fail_completion_audit,
    )

    with pytest.raises(ToolCompletionAuditPersistenceError) as caught:
        await run_tool(
            agent,
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=runtime,
            step_number=0,
            actor="supervisor",
        )

    assert caught.value.tool_id == WRITE_SESSION_MEMORY_TOOL.tool_id
    assert caught.value.tool_invocation_id
    assert isinstance(caught.value.__cause__, sqlite3.OperationalError)


@pytest.mark.asyncio
async def test_run_tool_does_not_recomplete_broker_persistence_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    expected = ToolCompletionAuditPersistenceError(
        tool_id=READ_TOOL.tool_id,
        tool_invocation_id="invocation-1",
    )

    async def fail_broker_completion(*_args: object, **_kwargs: object) -> None:
        raise expected

    finalize_invocation = MagicMock()
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime."
        "execution.run_broker_tool_wrapper",
        fail_broker_completion,
    )
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime."
        "execution.finalize_action_tool_invocation",
        finalize_invocation,
    )
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(READ_TOOL.tool_id,),
    )

    with pytest.raises(ToolCompletionAuditPersistenceError) as caught:
        await run_tool(
            MagicMock(),
            READ_TOOL,
            args={"path": "sample.txt"},
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=_runtime(),
            step_number=0,
            actor="supervisor",
        )

    assert caught.value is expected
    finalize_invocation.assert_not_called()


@pytest.mark.asyncio
async def test_thinking_budget_exceeded_finalizes_invocation_before_propagating(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(THINKING_TOOL.tool_id,),
    )
    state["token_budget"] = 1
    state["tokens_used"] = 0
    state["total_prompt_tokens"] = 0
    state["total_completion_tokens"] = 0
    sink = create_state_token_sink(state)
    agent = MagicMock()
    runner = MagicMock()

    async def exceed_budget(*, sink, **_kwargs):
        sink.record(
            LlmUsage(prompt_tokens=2, completion_tokens=0),
            stage="tool::thinking",
            may_raise=True,
        )
        raise AssertionError("token accounting must raise")

    runner.generate_text = AsyncMock(side_effect=exceed_budget)
    agent.create_tool_llm_runner.return_value = runner
    runtime = _runtime()

    with pytest.raises(TokenBudgetExceeded):
        await run_tool(
            agent,
            THINKING_TOOL,
            args={"viewpoints": ["a reviewer"], "question": "inspect the image"},
            state=state,  # type: ignore[arg-type]
            sink=sink,
            runtime=runtime,
            step_number=1,
            actor="supervisor",
        )

    with sqlite3.connect(tmp_path / "runtime.db") as connection:
        invocation_row = connection.execute(
            """
            SELECT status
            FROM tool_invocations
            ORDER BY started_at DESC
            LIMIT 1
            """
        ).fetchone()
        output_row = connection.execute(
            """
            SELECT output_json
            FROM tool_outputs
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()

    assert invocation_row == ("failed",)
    assert output_row is not None
    assert json.loads(str(output_row[0]))["error"]["error_type"] == (
        "TokenBudgetExceeded"
    )


@pytest.mark.asyncio
async def test_run_tool_finalizes_invocation_when_cancelled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A cancelled tool call must leave its audit row terminal."""

    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(THINKING_TOOL.tool_id,),
    )
    sink = create_state_token_sink(state)
    agent = MagicMock()
    runner = MagicMock()
    running = asyncio.Event()

    async def block_until_cancelled(**_kwargs: object) -> str:
        running.set()
        await asyncio.Event().wait()
        raise AssertionError("tool must not complete")

    runner.generate_text = AsyncMock(side_effect=block_until_cancelled)
    agent.create_tool_llm_runner.return_value = runner

    task = asyncio.ensure_future(
        run_tool(
            agent,
            THINKING_TOOL,
            args={"viewpoints": ["a reviewer"], "question": "inspect the state"},
            state=state,  # type: ignore[arg-type]
            sink=sink,
            runtime=_runtime(),
            step_number=1,
            actor="supervisor",
        )
    )
    await running.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    with sqlite3.connect(tmp_path / "runtime.db") as connection:
        invocation_row = connection.execute(
            """
            SELECT status
            FROM tool_invocations
            ORDER BY started_at DESC
            LIMIT 1
            """
        ).fetchone()
        output_row = connection.execute(
            """
            SELECT output_json
            FROM tool_outputs
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()

    assert invocation_row == ("canceled",)
    assert output_row is not None
    assert json.loads(str(output_row[0]))["error"]["error_type"] == "ToolCallCanceled"


@pytest.mark.asyncio
async def test_run_tool_records_validation_reject_to_local_audit(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )
    bootstrap_local_tooling_catalog(db_path=db_path, busy_timeout_ms=1_000)
    _insert_test_action(
        db_path=db_path,
        user_id="user-123",
        action_id="act-123",
        created_at="2025-01-01T00:00:00Z",
    )
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")

    agent = MagicMock()
    runtime = MagicMock()
    state = _base_state()
    context = ensure_action_scratch_execution_context(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-123",
        action_id="act-123",
        started_at="2025-01-01T00:00:00Z",
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    state["manifest_id"] = context.manifest_id
    state["execution_session_id"] = context.execution_session_id
    state["execution_network_policy"] = context.network_policy

    with pytest.raises(ToolValidationError):
        await run_tool(
            agent,
            WRITE_SESSION_MEMORY_TOOL,
            args={"use_goal_workers": "yes"},
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=runtime,
            step_number=0,
            actor="supervisor",
        )

    with sqlite3.connect(db_path) as connection:
        invocation_row = connection.execute(
            """
            SELECT intent_class, network_policy, status
            FROM tool_invocations
            ORDER BY started_at DESC
            LIMIT 1
            """
        ).fetchone()
        output_row = connection.execute(
            """
            SELECT output_json
            FROM tool_outputs
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()

    assert invocation_row == ("surgical_edit", "cloud-proxy-only", "failed")
    assert output_row is not None


@pytest.mark.asyncio
async def test_validation_reject_classifies_terminal_persistence_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )

    def fail_finalization(**_kwargs: object) -> None:
        raise sqlite3.OperationalError("validation terminal write failed")

    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime."
        "finalization_boundary.finalize_local_tool_result",
        fail_finalization,
    )

    with pytest.raises(ToolCompletionAuditPersistenceError) as caught:
        await run_tool(
            MagicMock(),
            WRITE_SESSION_MEMORY_TOOL,
            args={"use_goal_workers": "yes"},
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=_runtime(),
            step_number=1,
            actor="supervisor",
        )

    assert caught.value.tool_id == WRITE_SESSION_MEMORY_TOOL.tool_id
    assert isinstance(caught.value.__cause__, sqlite3.OperationalError)


@pytest.mark.asyncio
async def test_implementation_failure_classifies_terminal_persistence_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.execution."
        "run_validated_tool_impl",
        AsyncMock(side_effect=RuntimeError("implementation failed")),
    )

    def fail_finalization(**_kwargs: object) -> None:
        raise sqlite3.OperationalError("failure terminal write failed")

    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime."
        "finalization_boundary.finalize_local_tool_result",
        fail_finalization,
    )

    with pytest.raises(ToolCompletionAuditPersistenceError) as caught:
        await run_tool(
            MagicMock(),
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=_runtime(),
            step_number=1,
            actor="supervisor",
        )

    assert caught.value.tool_id == WRITE_SESSION_MEMORY_TOOL.tool_id
    assert isinstance(caught.value.__cause__, sqlite3.OperationalError)


@pytest.mark.asyncio
async def test_output_validation_failure_classifies_terminal_persistence_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.execution."
        "run_validated_tool_impl",
        AsyncMock(
            return_value=UnprojectedToolExecutionResult(
                step_id="invalid-output-step",
                tool_id=WRITE_SESSION_MEMORY_TOOL.tool_id,
                status="success",
                started_at="2026-08-12T00:00:00+00:00",
                completed_at="2026-08-12T00:00:01+00:00",
                output={"invalid": "plan output"},
            )
        ),
    )

    def fail_completion_record(**_kwargs: object) -> None:
        raise sqlite3.OperationalError("validation failure write failed")

    monkeypatch.setattr(
        "pantaray_agents.local_runtime.tooling.tool_result_finalization."
        "record_tool_invocation_completion",
        fail_completion_record,
    )

    with pytest.raises(ToolCompletionAuditPersistenceError) as caught:
        await run_tool(
            MagicMock(),
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=_runtime(),
            step_number=1,
            actor="supervisor",
        )

    assert caught.value.tool_id == WRITE_SESSION_MEMORY_TOOL.tool_id
    assert isinstance(caught.value.__cause__, sqlite3.OperationalError)


@pytest.mark.asyncio
async def test_run_tool_does_not_treat_unexpected_validation_setup_error_as_user_validation_failure(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )
    bootstrap_local_tooling_catalog(db_path=db_path, busy_timeout_ms=1_000)
    _insert_test_action(
        db_path=db_path,
        user_id="user-123",
        action_id="act-123",
        created_at="2025-01-01T00:00:00Z",
    )
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")

    agent = MagicMock()
    runtime = MagicMock()
    state = _base_state()
    context = ensure_action_scratch_execution_context(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-123",
        action_id="act-123",
        started_at="2025-01-01T00:00:00Z",
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    state["manifest_id"] = context.manifest_id
    state["execution_session_id"] = context.execution_session_id
    state["execution_network_policy"] = context.network_policy

    def _raise_runtime_error(*_args, **_kwargs) -> None:
        raise RuntimeError("schema setup failed")

    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.execution.validate_tool_args",
        _raise_runtime_error,
    )

    with pytest.raises(RuntimeError, match="schema setup failed"):
        await run_tool(
            agent,
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=runtime,
            step_number=0,
            actor="supervisor",
        )

    with sqlite3.connect(db_path) as connection:
        invocation_row = connection.execute(
            "SELECT 1 FROM tool_invocations ORDER BY started_at DESC LIMIT 1"
        ).fetchone()

    assert invocation_row is None


@pytest.mark.asyncio
async def test_run_tool_fails_closed_when_local_execution_context_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = MagicMock()
    runtime = MagicMock()
    state = _base_state()

    with pytest.raises(RuntimeError):
        await run_tool(
            agent,
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=runtime,
            step_number=0,
            actor="supervisor",
        )


def test_runtime_checkpoint_preserves_execution_session_identity() -> None:
    state = _base_state()
    state["manifest_id"] = "manifest-act-123"
    state["execution_session_id"] = "exec-123"
    state["execution_network_policy"] = "cloud-proxy-only"
    state["action_temp_dir"] = "/tmp/act-123"
    state["app_runtime_python"] = "/usr/bin/python3"
    state["read_access_scope"] = "workspace"

    checkpoint = build_runtime_state_checkpoint(state)
    restored = restore_runtime_state_checkpoint(
        checkpoint,
        expected_action_id="act-123",
        expected_suggestion_id="sug-123",
        expected_user_id="user-123",
    )

    assert restored["manifest_id"] == "manifest-act-123"
    assert restored["execution_session_id"] == "exec-123"
    assert restored["execution_network_policy"] == "cloud-proxy-only"


@pytest.mark.asyncio
async def test_run_tool_records_broker_output_and_file_reference(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )
    bootstrap_local_tooling_catalog(db_path=db_path, busy_timeout_ms=1_000)
    _insert_test_action(
        db_path=db_path,
        user_id="user-123",
        action_id="act-123",
        created_at="2025-01-01T00:00:00Z",
    )
    context = ensure_action_scratch_execution_context(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-123",
        action_id="act-123",
        started_at="2025-01-01T00:00:00Z",
        allowed_tool_ids=("read",),
    )
    target_file = context.workspace_path / "notes.txt"
    target_file.write_text("line-1\nline-2\n", encoding="utf-8")
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")

    agent = MagicMock()
    runtime = _runtime()
    state = _base_state()
    state["manifest_id"] = context.manifest_id
    state["execution_session_id"] = context.execution_session_id
    state["execution_network_policy"] = context.network_policy

    result = await run_tool(
        agent,
        READ_TOOL,
        args={"path": "notes.txt"},
        state=state,  # type: ignore[arg-type]
        sink=CountingSink(),
        runtime=runtime,
        step_number=1,
        actor="supervisor",
    )

    assert runtime.emit_action_step.call_args.args[0].tool_args == {
        "args": {"path": "notes.txt"}
    }
    assert result.status == "success"
    assert result.finalized_output.output["content"] == "line-1\nline-2\n"
    with sqlite3.connect(db_path) as connection:
        output_row = connection.execute(
            """
            SELECT search_text
            FROM tool_outputs
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()
        file_ref_row = connection.execute(
            """
            SELECT local_path
            FROM file_references
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()

    assert output_row == ("line-1\nline-2\n",)
    assert file_ref_row == (str(target_file.resolve()),)


@pytest.mark.asyncio
async def test_run_tool_preserves_large_read_page_in_history_and_audit(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )
    bootstrap_local_tooling_catalog(db_path=db_path, busy_timeout_ms=1_000)
    _insert_test_action(
        db_path=db_path,
        user_id="user-123",
        action_id="act-123",
        created_at="2025-01-01T00:00:00Z",
    )
    context = ensure_action_scratch_execution_context(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-123",
        action_id="act-123",
        started_at="2025-01-01T00:00:00Z",
        allowed_tool_ids=("read",),
    )
    content = "large tool output\n" * 1_500
    (context.workspace_path / "large.txt").write_text(content, encoding="utf-8")
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")

    state = _base_state()
    state["manifest_id"] = context.manifest_id
    state["execution_session_id"] = context.execution_session_id
    state["execution_network_policy"] = context.network_policy
    result = await run_tool(
        MagicMock(),
        READ_TOOL,
        args={"path": "large.txt"},
        state=state,  # type: ignore[arg-type]
        sink=CountingSink(),
        runtime=MagicMock(),
        step_number=1,
        actor="goal_worker",
    )

    assert isinstance(result.finalized_output.output, dict)
    output = result.finalized_output.output
    assert result.finalized_output.storage_kind == "inline_json"
    assert output["content"]
    assert content.startswith(output["content"])
    assert output["truncated"] is True
    assert output["next_offset"] is not None
    with sqlite3.connect(db_path) as connection:
        output_row = connection.execute(
            """
            SELECT output_json, search_text, stdout_text, stderr_text
            FROM tool_outputs
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()
        read_memory_count = connection.execute(
            "SELECT COUNT(*) FROM memory_nodes WHERE source_type = 'action_file_read'"
        ).fetchone()
    assert output_row is not None
    assert json.loads(str(output_row[0])) == result.finalized_output.output
    assert output_row[1:] == (output["content"], None, None)
    assert read_memory_count == (1,)


@pytest.mark.asyncio
async def test_run_tool_spills_large_non_broker_output_before_returning(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(MEMORY_SQL_TOOL.tool_id,),
    )
    raw_output = {
        "columns": ["c"],
        "rows": [{"c": "x" * 21_000}],
        "row_count": 1,
        "truncated": False,
        "notes": [],
    }
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.execution.run_validated_tool_impl",
        AsyncMock(
            return_value=UnprojectedToolExecutionResult(
                step_id="step-1",
                tool_id=MEMORY_SQL_TOOL.tool_id,
                status="success",
                started_at="2025-01-01T00:00:00Z",
                completed_at="2025-01-01T00:00:01Z",
                output=raw_output,
            )
        ),
    )

    result = await run_tool(
        MagicMock(),
        MEMORY_SQL_TOOL,
        args={"sql": "SELECT * FROM agent_actions"},
        state=state,  # type: ignore[arg-type]
        sink=CountingSink(),
        runtime=_runtime(),
        step_number=1,
        actor="supervisor",
    )

    output = result.finalized_output.output
    assert isinstance(output, dict)
    assert output["row_count"] == 1
    moved = output["rows"][0]["c"]  # type: ignore[index,call-overload]
    assert moved["storage"] == "action_file"
    assert Path(moved["path"]).read_text(encoding="utf-8") == "x" * 21_000


@pytest.mark.asyncio
async def test_run_tool_surfaces_output_schema_mismatch_after_failed_audit(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.execution.run_validated_tool_impl",
        AsyncMock(
            return_value=UnprojectedToolExecutionResult(
                step_id="step-invalid-output",
                tool_id=WRITE_SESSION_MEMORY_TOOL.tool_id,
                status="success",
                started_at="2025-01-01T00:00:00Z",
                completed_at="2025-01-01T00:00:01Z",
                output={"content": "not the tool output"},
            )
        ),
    )

    with pytest.raises(FinalizedToolExecutionError) as raised:
        await run_tool(
            MagicMock(),
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=_runtime(),
            step_number=1,
            actor="supervisor",
        )

    db_path = tmp_path / "runtime.db"
    with sqlite3.connect(db_path) as connection:
        invocation_row = connection.execute(
            """
            SELECT invocation_id, status
            FROM tool_invocations
            ORDER BY started_at DESC
            LIMIT 1
            """
        ).fetchone()
        output_row = connection.execute(
            """
            SELECT output_json, output_storage_kind
            FROM tool_outputs
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()

    assert invocation_row is not None
    assert invocation_row[1] == "failed"
    assert raised.value.tool_invocation_id == invocation_row[0]
    assert isinstance(raised.value.cause, ToolOutputValidationError)
    assert "does not match" in str(raised.value.cause)
    assert output_row is not None
    assert output_row[1] == "inline_json"
    assert json.loads(str(output_row[0]))["error"]["error_type"] == (
        "ToolOutputValidationError"
    )


@pytest.mark.asyncio
async def test_run_tool_preserves_impl_validation_error_after_failed_audit(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    validation_error = ToolValidationError(
        "selected requirement belongs to another goal",
        details={"requirement_id": "R2"},
    )
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.execution.run_validated_tool_impl",
        AsyncMock(side_effect=validation_error),
    )

    with pytest.raises(ToolValidationError) as raised:
        await run_tool(
            MagicMock(),
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=_runtime(),
            step_number=1,
            actor="supervisor",
        )

    assert raised.value is validation_error
    assert validation_error.tool_invocation_id is not None
    assert validation_error.finalized_output is not None
    assert validation_error.finalized_output.output["error"]["error_type"] == (
        "ToolValidationError"
    )

    with sqlite3.connect(tmp_path / "runtime.db") as connection:
        invocation_row = connection.execute(
            """
            SELECT invocation_id, status
            FROM tool_invocations
            ORDER BY started_at DESC
            LIMIT 1
            """
        ).fetchone()
    assert invocation_row == (validation_error.tool_invocation_id, "failed")


@pytest.mark.asyncio
async def test_run_tool_normalizes_broker_output_validation_failure(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(READ_TOOL.tool_id,),
    )
    output_error = ToolOutputValidationError("broker output does not match schema")
    output_error.tool_invocation_id = "broker-invocation"
    output_error.finalized_output = FinalizedToolOutput(
        output={"status": "error"},
        storage_kind="inline_json",
        owner_kind="tool_invocation",
        search_text=None,
        stdout_text=None,
        stderr_text=None,
    )
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.execution.run_broker_tool_wrapper",
        AsyncMock(side_effect=output_error),
    )

    with pytest.raises(FinalizedToolExecutionError) as raised:
        await run_tool(
            MagicMock(),
            READ_TOOL,
            args={"path": "README.md"},
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=_runtime(),
            step_number=1,
            actor="supervisor",
        )

    assert raised.value.cause is output_error
    assert raised.value.tool_invocation_id == "broker-invocation"
    assert raised.value.finalized_output is output_error.finalized_output


@pytest.mark.asyncio
async def test_run_tool_projects_non_broker_binary_output_before_returning(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    payload = b"\x00local tool binary\xff"
    raw_result = UnprojectedToolExecutionResult(
        step_id="step-binary",
        tool_id=WRITE_SESSION_MEMORY_TOOL.tool_id,
        status="success",
        started_at="2025-01-01T00:00:00Z",
        completed_at="2025-01-01T00:00:01Z",
        output=payload,
    )
    monkeypatch.setattr(
        "pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime.execution.run_validated_tool_impl",
        AsyncMock(return_value=raw_result),
    )

    result = await run_tool(
        MagicMock(),
        WRITE_SESSION_MEMORY_TOOL,
        args=_session_memory_args(),
        state=state,  # type: ignore[arg-type]
        sink=CountingSink(),
        runtime=_runtime(),
        step_number=1,
        actor="supervisor",
    )

    assert isinstance(result, ToolExecutionResult)
    assert isinstance(result.finalized_output.output, dict)
    assert result.finalized_output.output["media_type"] == "application/octet-stream"
    assert Path(str(result.finalized_output.output["path"])).read_bytes() == payload
    assert raw_result.output == payload


@pytest.mark.asyncio
async def test_run_tool_projects_broker_binary_output_before_returning(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(READ_TOOL.tool_id,),
    )
    payload = b"\x00broker tool binary\xff"
    raw_outcome = UnprojectedBrokerToolOutcome(
        status="success",
        output=payload,
    )
    # No read returns bytes, so the read's outcome is substituted.
    monkeypatch.setattr(
        "pantaray_agents.local_runtime.tooling.brokering.broker.run_read_executor",
        lambda **_kwargs: raw_outcome,
    )

    result = await run_tool(
        MagicMock(),
        READ_TOOL,
        args={"path": "raw.bin"},
        state=state,  # type: ignore[arg-type]
        sink=CountingSink(),
        runtime=MagicMock(),
        step_number=1,
        actor="goal_worker",
    )

    assert isinstance(result, ToolExecutionResult)
    assert isinstance(result.finalized_output.output, dict)
    assert result.finalized_output.output["media_type"] == "application/octet-stream"
    assert Path(str(result.finalized_output.output["path"])).read_bytes() == payload
    assert raw_outcome.output == payload


@pytest.mark.asyncio
async def test_run_tool_does_not_execute_broker_without_invocation_audit(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(READ_TOOL.tool_id,),
    )
    executor = MagicMock()
    monkeypatch.setattr(
        "pantaray_agents.local_runtime.tooling.brokering.broker.claim_broker_execution_start",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        "pantaray_agents.local_runtime.tooling.brokering.broker.run_read_executor",
        executor,
    )

    result = await run_tool(
        MagicMock(),
        READ_TOOL,
        args={"path": "raw.bin"},
        state=state,  # type: ignore[arg-type]
        sink=CountingSink(),
        runtime=MagicMock(),
        step_number=1,
        actor="goal_worker",
    )

    assert result.status == "error"
    assert isinstance(result.finalized_output.output, dict)
    error = result.finalized_output.output["error"]
    assert isinstance(error, dict)
    assert "invocation audit" in str(error["message"])
    executor.assert_not_called()


def _review_client(answer: str | None) -> SimpleNamespace:
    async def generate_content(**_kwargs: object) -> SimpleNamespace:
        if answer is None:
            raise LlmProxyExecutionError(
                error_code="PROXY_UPSTREAM_UNAVAILABLE",
                error_message="no review in this test",
                retryable=False,
            )
        return SimpleNamespace(text=answer, usage_metadata=None)

    return SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
        files=None,
    )


_ASK = '{"decision": "ask_user", "reason": "You did not ask to write there."}'
_ALLOW = '{"decision": "allow", "reason": "You asked to save notes there."}'


async def _patch_outside_the_workspace(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    client: SimpleNamespace,
    sink: StateTokenSink | None = None,
) -> tuple[ToolExecutionResult, Path, Path]:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )
    bootstrap_local_tooling_catalog(db_path=db_path, busy_timeout_ms=1_000)
    _insert_test_action(
        db_path=db_path,
        user_id="user-123",
        action_id="act-123",
        created_at="2025-01-01T00:00:00Z",
    )
    context = ensure_action_scratch_execution_context(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-123",
        action_id="act-123",
        started_at="2025-01-01T00:00:00Z",
        allowed_tool_ids=("apply_patch",),
    )
    outside = tmp_path_factory.mktemp("outside-folder").resolve()
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")

    agent = MagicMock()
    agent.client = client
    state = _base_state()
    state["manifest_id"] = context.manifest_id
    state["execution_session_id"] = context.execution_session_id
    state["execution_network_policy"] = context.network_policy

    # A run of a local job, so a Stop can reach it.
    with TraceContextManager(local_job_id="job-1"):
        result = await run_tool(
            agent,
            APPLY_PATCH_TOOL,
            args={
                "changes": [
                    {
                        "op": "add",
                        "path": str(outside / "notes.txt"),
                        "new_lines": ["line-2"],
                        "trailing_newline": True,
                    }
                ]
            },
            state=state,  # type: ignore[arg-type]
            sink=sink or CountingSink(),
            runtime=MagicMock(),
            step_number=1,
            actor="goal_worker",
        )
    return result, db_path, outside


def _approval_row(db_path: Path) -> tuple[object, ...]:
    with sqlite3.connect(db_path) as connection:
        return connection.execute(
            "SELECT status, approval_source, review_reason, "
            "(SELECT COUNT(*) FROM tool_invocations), tool_request_id "
            "FROM approval_sessions"
        ).fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("review", "status", "session"),
    [
        # No verdict and ask_user both leave the call to the user.
        (None, "processing", ("pending", "prompt", None, 0)),
        (
            _ASK,
            "processing",
            ("pending", "prompt", "You did not ask to write there.", 0),
        ),
        # An allow runs the call at once, as the user's approval would.
        (
            _ALLOW,
            "success",
            ("approved_once", "review", "You asked to save notes there.", 1),
        ),
    ],
    ids=["no-verdict", "ask-user", "allow"],
)
async def test_run_tool_puts_a_write_outside_the_workspace_to_the_approval_review(
    tmp_path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    review: str | None,
    status: str,
    session: tuple[object, ...],
) -> None:
    result, db_path, outside = await _patch_outside_the_workspace(
        tmp_path, tmp_path_factory, monkeypatch, _review_client(review)
    )

    assert result.status == status
    assert (outside / "notes.txt").exists() == (status == "success")
    approval_row = _approval_row(db_path)
    assert approval_row[:4] == session
    assert str(approval_row[4]).startswith("act-123:")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answers", [False, True], ids=["while-waiting", "as-it-allows"]
)
async def test_a_stop_during_the_approval_review_approves_and_writes_nothing(
    tmp_path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    answers: bool,
) -> None:
    async def generate_content(**_kwargs: object) -> SimpleNamespace:
        # The user presses Stop while the review is in flight.
        with sqlite3.connect(tmp_path / "runtime.db") as connection:
            connection.execute(
                "UPDATE agent_actions SET status = 'canceled' WHERE action_id = 'act-123'"
            )
        if not answers:
            await asyncio.Event().wait()
        return SimpleNamespace(text=_ALLOW, usage_metadata=None)

    client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
        files=None,
    )
    async with asyncio.timeout(5):
        result, db_path, outside = await _patch_outside_the_workspace(
            tmp_path, tmp_path_factory, monkeypatch, client
        )

    assert result.status == "processing"
    assert not (outside / "notes.txt").exists()
    assert _approval_row(db_path)[:4] == ("pending", "prompt", None, 0)


@pytest.mark.asyncio
async def test_run_tool_records_actual_bash_cwd_and_runtime_timeout_in_local_audit(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )
    bootstrap_local_tooling_catalog(db_path=db_path, busy_timeout_ms=1_000)
    _insert_test_action(
        db_path=db_path,
        user_id="user-123",
        action_id="act-123",
        created_at="2025-01-01T00:00:00Z",
    )
    context = ensure_action_scratch_execution_context(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-123",
        action_id="act-123",
        started_at="2025-01-01T00:00:00Z",
        allowed_tool_ids=("bash",),
    )
    executable_path = context.workspace_path / "scripts" / "pwd"
    executable_path.parent.mkdir(parents=True, exist_ok=True)
    executable_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable_path.chmod(
        executable_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    )
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")
    monkeypatch.setattr(
        "pantaray_agents.local_runtime.tooling.brokering.broker.run_command_via_sandbox",
        AsyncMock(
            return_value=UnprojectedBrokerToolOutcome(
                status="success",
                output={
                    "status": "success",
                    "exit_code": 0,
                    "stdout": "",
                    "stderr": "",
                },
            )
        ),
    )
    monkeypatch.setattr(
        "pantaray_agents.local_runtime.tooling.brokering.broker_command_validation.resolve_runtime_budget",
        lambda **_kwargs: RuntimeBudgetResolution(
            broker_local=BrokerLocalBudget(
                child_count_limit=8,
                open_file_lease_limit=8,
            ),
            sandbox_launch=SandboxLaunchBudget(
                timeout_ms=12_345,
                stdout_max_bytes=1_048_576,
                stderr_max_bytes=1_048_576,
                temp_storage_limit_bytes=67_108_864,
            ),
        ),
    )

    agent = MagicMock()
    runtime = MagicMock()
    state = _base_state()
    state["manifest_id"] = context.manifest_id
    state["execution_session_id"] = context.execution_session_id
    state["execution_network_policy"] = context.network_policy

    result = await run_tool(
        agent,
        BASH_TOOL,
        args={"command": "pwd", "cwd": "scripts"},
        state=state,  # type: ignore[arg-type]
        sink=CountingSink(),
        runtime=runtime,
        step_number=1,
        actor="goal_worker",
    )
    assert result.status == "success"

    with sqlite3.connect(db_path) as connection:
        invocation_row = connection.execute(
            """
            SELECT cwd, timeout_ms
            FROM tool_invocations
            ORDER BY started_at DESC
            LIMIT 1
            """
        ).fetchone()

    assert invocation_row == (str(executable_path.parent), 12_345)


@pytest.mark.asyncio
async def test_a_review_that_spends_the_token_budget_approves_and_runs_nothing(
    tmp_path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def generate_content(**_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            text=_ALLOW,
            usage_metadata={"prompt_token_count": 500, "candidates_token_count": 20},
        )

    client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
        files=None,
    )
    state = _base_state()
    state["token_budget"] = 100
    sink = StateTokenSink(
        ActionTokenAccountingService(
            TokenAccountingDeps(
                build_agent_error=lambda **values: AgentError.model_validate(
                    {"severity": "error", **values}
                )
            )
        ),
        state,  # type: ignore[arg-type]
    )

    def written() -> set[Path]:
        return set(tmp_path_factory.getbasetemp().glob("outside-folder*/notes.txt"))

    before = written()
    with pytest.raises(TokenBudgetExceeded):
        await _patch_outside_the_workspace(
            tmp_path, tmp_path_factory, monkeypatch, client, sink
        )

    assert written() == before
    assert _approval_row(tmp_path / "runtime.db")[:4] == ("pending", "prompt", None, 0)


def _cancel_running_invocation_from_outside(db_path: Path) -> str:
    """What cancelling the Action does to a call that is still running."""

    with sqlite3.connect(db_path) as connection:
        (invocation_id,) = connection.execute(
            "SELECT invocation_id FROM tool_invocations WHERE status = 'running'"
        ).fetchone()
    assert cancel_inflight_tool_invocation(
        db_path=db_path,
        busy_timeout_ms=1_000,
        invocation_id=invocation_id,
        completed_at="2025-01-01T00:00:05Z",
    ).canceled
    return str(invocation_id)


def _invocation_terminal(db_path: Path, invocation_id: str) -> tuple[str, str]:
    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            """
            SELECT invocation.status, output.output_json
            FROM tool_invocations AS invocation
            JOIN tool_outputs AS output USING (invocation_id)
            WHERE invocation.invocation_id = ?
            """,
            (invocation_id,),
        ).fetchone()
    return str(row[0]), str(row[1])


def _lose_the_race_to_an_outside_cancel(
    monkeypatch: pytest.MonkeyPatch, *, db_path: Path, after_cancel: str
) -> list[str]:
    from pantaray_agents.agents.action_agent.runtime.handlers.tool_runtime import (
        execution as execution_module,
    )

    run_impl = execution_module.run_validated_tool_impl
    canceled_ids: list[str] = []

    async def _run_then_find_it_canceled(*args, **kwargs):
        result = await run_impl(*args, **kwargs)
        canceled_ids.append(_cancel_running_invocation_from_outside(db_path))
        if after_cancel == "raise":
            raise RuntimeError("the tool's own failure after the cancel")
        if after_cancel == "cancelled":
            raise asyncio.CancelledError
        return result

    monkeypatch.setattr(
        execution_module, "run_validated_tool_impl", _run_then_find_it_canceled
    )
    return canceled_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("after_cancel", ["return", "raise"])
async def test_tool_finishing_after_an_outside_cancel_ends_canceled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    after_cancel: str,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    db_path = tmp_path / "runtime.db"
    canceled_ids = _lose_the_race_to_an_outside_cancel(
        monkeypatch, db_path=db_path, after_cancel=after_cancel
    )

    with pytest.raises(FinalizedToolExecutionError) as raised:
        await run_tool(
            MagicMock(),
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=_runtime(),
            step_number=1,
            actor="supervisor",
        )

    assert raised.value.tool_invocation_id == canceled_ids[0]
    if after_cancel == "return":
        assert isinstance(raised.value.cause, ToolCallCanceled)
    status, output_json = _invocation_terminal(db_path, canceled_ids[0])
    assert status == "canceled"
    assert "ActionCanceledToolInvocation" in output_json
    # The error step is saved with the output the cancel stored, not a new one.
    assert raised.value.finalized_output.output == json.loads(output_json)
    assert raised.value.finalized_output.owner_kind == "tool_invocation"


@pytest.mark.asyncio
async def test_cancellation_after_an_outside_cancel_is_not_an_audit_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    state = _install_local_runtime_context(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        allowed_tool_ids=(WRITE_SESSION_MEMORY_TOOL.tool_id,),
    )
    db_path = tmp_path / "runtime.db"
    canceled_ids = _lose_the_race_to_an_outside_cancel(
        monkeypatch, db_path=db_path, after_cancel="cancelled"
    )

    with pytest.raises(asyncio.CancelledError):
        await run_tool(
            MagicMock(),
            WRITE_SESSION_MEMORY_TOOL,
            args=_session_memory_args(),
            state=state,  # type: ignore[arg-type]
            sink=CountingSink(),
            runtime=_runtime(),
            step_number=1,
            actor="supervisor",
        )

    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    status, output_json = _invocation_terminal(db_path, canceled_ids[0])
    assert status == "canceled"
    assert "ActionCanceledToolInvocation" in output_json

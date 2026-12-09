from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from pantaray_agents.action_status import (
    ACTION_FAILURE_STAGE_RUNNING_FAILED,
    build_finalize_action_terminal_command,
)
from pantaray_agents.agents.action_agent.runtime.checkpoint import (
    build_runtime_state_checkpoint,
)
from pantaray_agents.agents.action_agent.runtime.handlers.nodes.user_request import (
    project_persisted_user_request_step,
)
from pantaray_agents.agents.action_agent.runtime.state import create_initial_state
from pantaray_agents.local_runtime.memory_catalog.checkpoint import (
    serialize_memory_draft,
)
from pantaray_agents.local_runtime.memory_catalog.draft import create_memory_draft
from pantaray_agents.local_runtime.memory_catalog.models import MemoryDocument
from pantaray_agents.local_runtime.memory_catalog.repository import (
    ensure_preparing_node,
)
from pantaray_agents.local_runtime.runtime.action_feedback_evidence import (
    ActionFeedbackEvidence,
    load_action_feedback_evidence_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_job_runtime_repository import (
    ActionJobExecutionContext,
    ActionJobRuntimeRepository,
)
from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_TODO_CONTINUE_REQUEST_TEXT,
)
from pantaray_agents.local_runtime.runtime.action_message_withdrawal import (
    ActionMessageAdoptedError,
    withdraw_action_message,
)
from pantaray_agents.local_runtime.runtime.action_messages import (
    ExistingActionTarget,
    NewActionTarget,
    StartedActionMessageResult,
    SubmitActionMessageCommand,
    SubmitActionMessageResult,
    submit_action_message,
)
from pantaray_agents.local_runtime.runtime.action_terminal_repository import (
    ActionTerminalRepository,
)
from pantaray_agents.local_runtime.runtime.identity import (
    register_logged_out_owner,
    reset_logged_out_owner,
)
from pantaray_agents.local_runtime.runtime.job_queue_runtime import (
    claim_next_pending_action_job,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.users import ensure_user_row
from pantaray_agents.schema.agent.action import RuntimeStateCheckpointPayload
from pantaray_agents.schema.agent.action_message import ActionUserMessageInput

from .migrated_db import prepare_test_database

_USER = "user-1"
_OTHER_USER = "user-2"
_BUSY_TIMEOUT_MS = 1_000


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(
        db_path=db_path,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        migrations=load_default_migrations(),
    )
    with closing(sqlite3.connect(db_path)) as connection, connection:
        for user_id in (_USER, _OTHER_USER):
            ensure_user_row(connection, user_id=user_id, timestamp=now_utc_iso())
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", str(_BUSY_TIMEOUT_MS))
    register_logged_out_owner(_USER)
    yield db_path
    reset_logged_out_owner()


def _submit(
    message_id: str,
    content: str,
    *,
    action_id: str | None = None,
    expected_process_id: str | None = None,
) -> SubmitActionMessageResult:
    return submit_action_message(
        SubmitActionMessageCommand(
            user_id=_USER,
            target=(
                NewActionTarget()
                if action_id is None
                else ExistingActionTarget(
                    action_id=action_id, expected_process_id=expected_process_id
                )
            ),
            message=ActionUserMessageInput(message_id=message_id, content=content),
        )
    )


def _read(
    db_path: Path,
    step: SubmitActionMessageResult,
    *,
    user_id: str = _USER,
) -> ActionFeedbackEvidence | None:
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        return load_action_feedback_evidence_in_connection(
            connection=connection,
            user_id=user_id,
            action_id=step.action_id,
            feedback_step_id=step.user_step_id,
        )


async def _finish(
    db_path: Path,
    run: StartedActionMessageResult,
    *,
    output: str | None,
    prior_context: ActionJobExecutionContext | None = None,
) -> tuple[str, ActionJobExecutionContext]:
    payload = claim_next_pending_action_job(
        db_path=db_path,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        owner_user_id=_USER,
        claimed_by="test-worker",
    )
    assert payload is not None and payload["job_id"] == run.job_id
    preparation = ActionJobRuntimeRepository(
        db_path=db_path, busy_timeout_ms=_BUSY_TIMEOUT_MS
    ).prepare_execution(payload=payload, started_at=now_utc_iso())
    assert preparation.skip_outcome is None
    context = preparation.context
    memory_draft_json = None
    if output is not None:
        with closing(sqlite3.connect(db_path)) as connection, connection:
            connection.row_factory = sqlite3.Row
            configure_connection(connection, _BUSY_TIMEOUT_MS)
            node = ensure_preparing_node(
                connection=connection,
                user_id=_USER,
                source="action",
                source_record_id=run.action_id,
            )
        draft = create_memory_draft(
            user_id=_USER,
            owner_node_id=node.node_id,
            base_revision_id=node.current_revision_id,
            documents=(MemoryDocument("body.md", output),),
        )
        memory_draft_json = serialize_memory_draft(draft).model_dump_json()

    event_id = f"{run.process_id}-completed"
    completed_at = now_utc_iso()
    succeeded = output is not None
    command = build_finalize_action_terminal_command(
        process_completed_event_id=event_id,
        suggestion_id=None,
        user_id=_USER,
        command_id=context.command_id,
        process_id=run.process_id,
        action_id=run.action_id,
        accepted_at=context.accepted_at,
        completed_at=completed_at,
        action_status="success" if succeeded else "error",
        final_output=output,
        memory_draft_json=memory_draft_json,
        failure_code=None if succeeded else "test_failure",
        failure_stage=None if succeeded else ACTION_FAILURE_STAGE_RUNNING_FAILED,
        failure_message_public=None if succeeded else "The output was unavailable.",
    )
    checkpoint = None
    if prior_context is not None:
        assert output is not None
        checkpoint = _terminal_checkpoint(
            run.action_id, prior_context, context, completed_at, output
        )
    await ActionTerminalRepository(
        db_path=db_path, busy_timeout_ms=_BUSY_TIMEOUT_MS
    ).finalize_action_job_terminal(
        command=command,
        job_id=run.job_id,
        runtime_state_checkpoint=checkpoint,
    )
    return event_id, context


def _terminal_checkpoint(
    action_id: str,
    previous: ActionJobExecutionContext,
    current: ActionJobExecutionContext,
    completed_at: str,
    output: str,
) -> RuntimeStateCheckpointPayload:
    state = create_initial_state(
        user_id=_USER,
        suggestion_id=None,
        action_id=action_id,
        started_at=previous.accepted_at,
        max_steps=20,
        max_tool_steps=10,
        token_budget=None,
    )
    state["phase"] = "executing"
    for turn in (previous, current):
        state = project_persisted_user_request_step(
            state,
            step_id=turn.user_step_id,
            step_number=turn.user_step_number,
            local_step_number=turn.user_step_local_step_number,
            short_step_id=turn.user_step_short_id,
            request_text=turn.user_message.content,
            occurred_at=turn.accepted_at,
            history_phase="executing",
        )
    state["status"] = "success"
    state["updated_at"] = completed_at
    state["final_output"] = output
    return build_runtime_state_checkpoint(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("target_last_run", [False, True])
async def test_feedback_keeps_the_result_at_acceptance_after_a_later_result(
    runtime: Path, target_last_run: bool
) -> None:
    initial = _submit("original", "Make a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    assert _read(runtime, initial) is None
    original_event_id, _ = await _finish(runtime, initial, output="Original proposal.")
    feedback = _submit(
        "feedback",
        "Please make the pricing concrete.",
        action_id=initial.action_id,
        expected_process_id=initial.process_id if target_last_run else None,
    )
    assert isinstance(feedback, StartedActionMessageResult)
    evidence = _read(runtime, feedback)
    assert evidence == ActionFeedbackEvidence(
        action_id=initial.action_id,
        feedback_step_id=feedback.user_step_id,
        feedback_message=ActionUserMessageInput(
            message_id="feedback", content="Please make the pricing concrete."
        ),
        prior_process_id=initial.process_id,
        prior_terminal_event_id=original_event_id,
        prior_request=ActionUserMessageInput(
            message_id="original", content="Make a proposal."
        ),
        prior_final_output="Original proposal.",
    )
    assert _read(runtime, feedback, user_id=_OTHER_USER) is None

    await _finish(runtime, feedback, output="Updated proposal.")
    assert _read(runtime, feedback) == evidence


@pytest.mark.asyncio
async def test_feedback_does_not_skip_an_intervening_failure(runtime: Path) -> None:
    initial = _submit("original", "Make a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    await _finish(runtime, initial, output="Original proposal.")
    failed = _submit("new-request", "Find new evidence.", action_id=initial.action_id)
    assert isinstance(failed, StartedActionMessageResult)
    await _finish(runtime, failed, output=None)
    feedback = _submit("feedback", "Please try again.", action_id=initial.action_id)

    assert _read(runtime, feedback) is None


@pytest.mark.asyncio
async def test_feedback_addressed_to_an_active_run_cannot_bind_to_an_earlier_result(
    runtime: Path,
) -> None:
    initial = _submit("original", "Make a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    _, prior_context = await _finish(runtime, initial, output="Original proposal.")
    running = _submit("running", "A new request.", action_id=initial.action_id)
    assert isinstance(running, StartedActionMessageResult)
    pending = _submit(
        "withdrawn",
        "Please make the pricing concrete.",
        action_id=initial.action_id,
        expected_process_id=running.process_id,
    )
    assert pending.disposition == "pending"
    assert _read(runtime, pending) is None

    withdraw_action_message(
        user_id=_USER, action_id=initial.action_id, step_id=pending.user_step_id
    )
    assert _read(runtime, pending) is None

    adopted = _submit(
        "adopted",
        "Please include the assumptions too.",
        action_id=initial.action_id,
        expected_process_id=running.process_id,
    )
    assert adopted.disposition == "pending"
    await _finish(runtime, running, output="More detail.", prior_context=prior_context)

    with pytest.raises(ActionMessageAdoptedError):
        withdraw_action_message(
            user_id=_USER, action_id=initial.action_id, step_id=adopted.user_step_id
        )
    assert _read(runtime, adopted) is None


@pytest.mark.asyncio
async def test_automatic_todo_pickup_is_not_user_feedback(runtime: Path) -> None:
    initial = _submit("original", "Make a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    await _finish(runtime, initial, output="Original proposal.")
    pickup = submit_action_message(
        SubmitActionMessageCommand(
            user_id=_USER,
            origin="todo_pickup",
            target=ExistingActionTarget(
                action_id=initial.action_id, expected_process_id=None
            ),
            message=ActionUserMessageInput(
                message_id="pickup", content=ACTION_TODO_CONTINUE_REQUEST_TEXT
            ),
        )
    )
    assert isinstance(pickup, StartedActionMessageResult)

    assert _read(runtime, pickup) is None

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import closing, suppress
from datetime import UTC, datetime
from functools import partial
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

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
from pantaray_agents.application.action.ports import ActionAssistantMessageEmission
from pantaray_agents.auth_http import authentication_failed_exception
from pantaray_agents.hooks.definitions import HookDefinition, RunJob
from pantaray_agents.hooks.engine import run_hook_tick
from pantaray_agents.local_runtime.action_conversation.history_deletion import (
    delete_history_item,
)
from pantaray_agents.local_runtime.agent_state import LocalActionRepository
from pantaray_agents.local_runtime.hooks.builtin import builtin_hooks
from pantaray_agents.local_runtime.hooks.events import ActionFeedbackRequested
from pantaray_agents.local_runtime.hooks.inbox import SqliteHookInbox, record_event_for
from pantaray_agents.local_runtime.hooks.jobs import enqueue_hook_job, run_is_active
from pantaray_agents.local_runtime.hooks.states import SqliteHookStateStore
from pantaray_agents.local_runtime.llm_proxy.content_files import prepare_content_file
from pantaray_agents.local_runtime.memory_catalog.checkpoint import (
    serialize_memory_draft,
)
from pantaray_agents.local_runtime.memory_catalog.draft import create_memory_draft
from pantaray_agents.local_runtime.memory_catalog.models import MemoryDocument
from pantaray_agents.local_runtime.memory_catalog.repository import (
    ensure_preparing_node,
)
from pantaray_agents.local_runtime.runtime.action_feedback_artifacts import (
    commentary_artifact_snapshot_key,
)
from pantaray_agents.local_runtime.runtime.action_feedback_evidence import (
    ActionFeedbackEvidence,
    load_action_feedback_evidence_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_feedback_outcome import (
    VerifiedActionFeedbackReceipt,
    load_latest_verified_action_feedback,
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
from pantaray_agents.local_runtime.runtime.action_terminal_feedback_artifacts import (
    capture_commentary_feedback_artifacts,
)
from pantaray_agents.local_runtime.runtime.action_terminal_repository import (
    ActionTerminalRepository,
)
from pantaray_agents.local_runtime.runtime.action_user_adoption import (
    adopt_pending_action_user_steps_at_parent_think,
)
from pantaray_agents.local_runtime.runtime.identity import (
    register_logged_out_owner,
    reset_logged_out_owner,
)
from pantaray_agents.local_runtime.runtime.job_queue_runtime import (
    claim_next_pending_action_job,
)
from pantaray_agents.local_runtime.runtime.job_types import (
    LOCAL_ACTION_FEEDBACK_JOB_TYPE,
)
from pantaray_agents.local_runtime.runtime.local_worker import (
    LocalJobExecutionError,
    build_default_local_worker_specs,
    run_next_local_job,
)
from pantaray_agents.local_runtime.runtime.process_events import (
    append_local_action_step_event,
    append_process_event_in_connection,
)
from pantaray_agents.local_runtime.runtime.runtime_env import (
    read_local_runtime_artifact_root,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.users import ensure_user_row
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    resolve_action_storage_paths,
)
from pantaray_agents.local_runtime.tooling.bootstrap import (
    ensure_action_scratch_execution_context,
)
from pantaray_agents.local_runtime.tooling.repository.workspace_settings import (
    create_workspace_folder,
    create_workspace_project,
)
from pantaray_agents.routers.action_feedback_results import (
    router as feedback_result_router,
)
from pantaray_agents.schema.action_conversation import ActionAssistantMessageEventData
from pantaray_agents.schema.agent.action import (
    ActionAgentRequest,
    RuntimeStateCheckpointPayload,
    StepType,
)
from pantaray_agents.schema.agent.action_assistant_message import (
    ActionAssistantMessageStep,
    ActionLlmTurnCommit,
)
from pantaray_agents.schema.agent.action_message import (
    ActionUserMessageInput,
    SuggestionApprovalInput,
)
from pantaray_agents.schema.agent.base import StepStatusType
from pantaray_agents.tasks.internal_jobs.action_feedback import (
    ACTION_FEEDBACK_PREPARED_EVENT,
)
from pantaray_agents.tasks.internal_jobs.action_feedback_document_baseline import (
    ActionFeedbackDocumentEvidenceError,
)
from pantaray_agents.tasks.internal_jobs.action_feedback_visual_reference import (
    ground_feedback_reference_hint,
    load_feedback_visual_reference,
)
from pantaray_agents.utils.llm_types import GenerateContentConfig
from pantaray_llm.contracts.action_turn import (
    LlmActionTurnRequest,
    LlmActionTurnResponse,
)
from pantaray_llm.contracts.json_value import JSONValue
from pantaray_llm.contracts.tool_use import LlmToolCall
from pantaray_llm.profiles import ACTION_EXECUTING_PROFILE_ID, SUGGESTION_PROFILE_ID

from .migrated_db import prepare_test_database
from .test_action_feedback_artifacts import _link
from .test_action_feedback_document_revision import _html, _pdf, _PrintingDesktop
from .test_suggestion_html_pages import desktop_session
from .worker_daemon_test_support import set_minimum_local_runtime_env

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
    feedback_source_step_id: str | None = None,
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
            message=ActionUserMessageInput(
                message_id=message_id,
                content=content,
                feedback_source_step_id=feedback_source_step_id,
            ),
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


def _prepare_action(
    db_path: Path, run: StartedActionMessageResult
) -> ActionJobExecutionContext:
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
    return preparation.context


async def _finish(
    db_path: Path,
    run: StartedActionMessageResult,
    *,
    output: str | Callable[[], str] | None,
    prior_context: ActionJobExecutionContext | None = None,
    context: ActionJobExecutionContext | None = None,
) -> tuple[str, ActionJobExecutionContext]:
    context = context or _prepare_action(db_path, run)
    if callable(output):
        output = output()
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
        suggestion_id=context.suggestion_id,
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
        source_event_id=original_event_id,
        source_kind="terminal",
        prior_request=ActionUserMessageInput(
            message_id="original", content="Make a proposal."
        ),
        source_text="Original proposal.",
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
async def test_automatic_todo_pickup_is_not_user_feedback(
    runtime: Path, feedback_hook: HookDefinition
) -> None:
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
    assert not _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)


def _feedback_inbox(db_path: Path) -> SqliteHookInbox:
    return SqliteHookInbox(
        db_path=db_path, busy_timeout_ms=_BUSY_TIMEOUT_MS, user_id=_USER
    )


_FEEDBACK_HOOK_ID = "builtin.action_feedback"


@pytest.fixture
def feedback_hook() -> HookDefinition:
    return next(hook for hook in builtin_hooks() if hook.id == _FEEDBACK_HOOK_ID)


def _feedback_tick(
    db_path: Path, hook: HookDefinition, *, connected: bool = True
) -> None:
    run = hook.run
    assert isinstance(run, RunJob)
    run_hook_tick(
        (hook,),
        now=datetime.now(UTC),
        local_zone=lambda: UTC,
        states=SqliteHookStateStore(
            db_path=db_path, busy_timeout_ms=_BUSY_TIMEOUT_MS, user_id=_USER
        ),
        inbox=_feedback_inbox(db_path),
        gate_is_open=lambda gate: gate == "owner_settled" or connected,
        predicate_holds=lambda _name, _event: True,
        run_is_active=lambda _hook: run_is_active(
            run,
            db_path=db_path,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            user_id=_USER,
        ),
        enqueue=lambda fire: enqueue_hook_job(
            fire, db_path=db_path, busy_timeout_ms=_BUSY_TIMEOUT_MS, user_id=_USER
        ),
    )


def _intake_worker(db_path: Path) -> bool:
    specs = build_default_local_worker_specs(action_runner=lambda _payload: None)
    return run_next_local_job(
        db_path=db_path,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        claimed_by="test-feedback-worker",
        specs={LOCAL_ACTION_FEEDBACK_JOB_TYPE: specs[LOCAL_ACTION_FEEDBACK_JOB_TYPE]},
    )


def _prepared_feedback(db_path: Path) -> list[tuple[str, dict[str, object]]]:
    with closing(sqlite3.connect(db_path)) as connection:
        return [
            (action_id, json.loads(payload))
            for action_id, payload in connection.execute(
                """
                SELECT processes.action_id, process_events.payload_json
                FROM process_events JOIN processes USING (process_id)
                WHERE event_name = ?
                """,
                (ACTION_FEEDBACK_PREPARED_EVENT,),
            )
        ]


@pytest.fixture
def feedback_classifications() -> list[dict[str, JSONValue]]:
    return []


@pytest.fixture
def feedback_models(
    monkeypatch: pytest.MonkeyPatch,
    feedback_classifications: list[dict[str, JSONValue]],
) -> list[dict[str, JSONValue]]:
    """Run the real native-tool request through a stub provider."""
    replies: list[dict[str, JSONValue]] = []

    async def generate_content(
        *, contents: object, config: GenerateContentConfig
    ) -> object:
        assert isinstance(contents, list) and contents
        assert config.tool_use is not None
        tool_name = config.tool_use.tools[0].name
        if tool_name == "submit_action_feedback":
            (prompt,) = contents
            assert isinstance(prompt, str)
            feedback_classifications.append(json.loads(prompt[prompt.index("{") :]))
        assert config.inference_profile == (
            ACTION_EXECUTING_PROFILE_ID
            if tool_name == "submit_revised_answer"
            else SUGGESTION_PROFILE_ID
        )
        return SimpleNamespace(
            tool_calls=(
                LlmToolCall(
                    call_id="review",
                    name=tool_name,
                    arguments=replies.pop(0),
                ),
            ),
            usage_metadata=None,
        )

    monkeypatch.setattr(
        "pantaray_agents.dependencies.get_llm_client",
        lambda: SimpleNamespace(
            aio=SimpleNamespace(
                models=SimpleNamespace(generate_content=generate_content)
            )
        ),
    )
    monkeypatch.setattr(
        "pantaray_agents.local_runtime.runtime.local_worker.read_configured",
        lambda: True,
    )
    monkeypatch.setattr(
        "pantaray_agents.local_runtime.runtime.local_worker.background_requests_can_send",
        lambda: True,
    )
    return replies


_BASELINE = "The price depends."
_CORRECTION = "Please replace the vague price with $120 monthly and $1,440 total."
_REVISED = "The proposal costs $120 per month and $1,440 in total."
_REQUESTER_NOTE = "Who should receive this quote?"
_CRITERION = "State figures for a month and for the whole proposal."


async def _adopt_quoted_correction(
    db_path: Path,
    *,
    commentary: str | Callable[[StartedActionMessageResult], str],
    correction_text: str = _CORRECTION,
) -> tuple[StartedActionMessageResult, SubmitActionMessageResult, str]:
    initial = _submit("original", "Write a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    context = _prepare_action(db_path, initial)
    resolve_action_storage_paths(
        db_path=db_path, user_id=_USER, action_id=initial.action_id
    ).workspace.mkdir(parents=True)
    occurred_at = now_utc_iso()
    source = ActionAssistantMessageStep(
        step_id="quoted-draft",
        step_number=2,
        local_step_number=2,
        short_step_id="S-2-ASSISTANT",
        content=commentary(initial) if callable(commentary) else commentary,
        created_at=occurred_at,
    )
    repo = LocalActionRepository(db_path=db_path, busy_timeout_ms=_BUSY_TIMEOUT_MS)
    persisted = await repo.save_action_step(
        step_id="draft-think",
        user_id=_USER,
        action_id=initial.action_id,
        step_number=3,
        local_step_number=3,
        short_step_id="S-3-THINK",
        step_type=StepType.LLM_OUTPUT,
        step_name="supervisor_think",
        status=StepStatusType.SUCCESS,
        goal_handle="S",
        parent_step_id=context.user_step_id,
        llm_response_text="Continue drafting.",
        runtime_state_checkpoint={"step": 4},
        runtime_state_checkpoint_version=4,
        started_at=occurred_at,
        completed_at=occurred_at,
        llm_turn=ActionLlmTurnCommit(
            user_step_id=context.user_step_id, messages=(source,)
        ),
    )
    assert persisted.error is None
    if callable(commentary):
        capture_commentary_feedback_artifacts(
            db_path=db_path,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            user_id=_USER,
            action_id=initial.action_id,
            job_id=initial.job_id,
            process_id=initial.process_id,
            step=ActionAssistantMessageEmission(
                step_id=source.step_id,
                step_number=source.step_number,
                commentary=source.content,
            ),
        )
    publication = ActionAssistantMessageEventData(
        action_id=initial.action_id,
        process_id=initial.process_id,
        step_kind="assistant",
        step_id=source.step_id,
        step_number=source.step_number,
        status="success",
    ).model_dump(mode="json")
    source_event_id = append_local_action_step_event(
        db_path=db_path,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        process_id=initial.process_id,
        payload=publication,
    )
    assert source_event_id is not None
    correction = _submit(
        "correction",
        correction_text,
        action_id=initial.action_id,
        expected_process_id=initial.process_id,
        feedback_source_step_id=source.step_id,
    )
    assert correction.disposition == "pending"
    assert _read(db_path, correction) is None
    # A retried notification for the same immutable step must keep its first identity.
    assert (
        append_local_action_step_event(
            db_path=db_path,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            process_id=initial.process_id,
            payload=publication,
        )
        != source_event_id
    )
    request = ActionAgentRequest(
        user_id=_USER,
        action_id=initial.action_id,
        user_step_id=context.user_step_id,
        user_step_number=context.user_step_number,
        user_step_local_step_number=context.user_step_local_step_number,
        user_step_short_id=context.user_step_short_id,
        user_step_created_at=context.user_step_created_at,
        user_message=context.user_message,
    )
    state = create_initial_state(
        user_id=_USER,
        suggestion_id=None,
        action_id=initial.action_id,
        started_at=context.accepted_at,
        max_steps=20,
        max_tool_steps=10,
        token_budget=None,
    )
    state["phase"] = "executing"
    state["step"] = 4
    state["context"]["local_step_counters"]["S"] = 3
    adopt_pending_action_user_steps_at_parent_think(
        db_path=db_path,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        job_id=initial.job_id,
        process_id=initial.process_id,
        request=request,
        state=state,
    )
    await _finish(
        db_path, initial, output="The final report is already priced.", context=context
    )
    return initial, correction, source_event_id


def _delivery_review(answer: str, notes: str | None = None) -> dict[str, JSONValue]:
    citations: list[JSONValue] = [
        {"evidence_id": "candidate:answer", "modality": "text", "quote": answer}
    ]
    if notes is not None:
        citations.append(
            {"evidence_id": "candidate:notes", "modality": "text", "quote": notes}
        )
    return {
        "criterion_id": "delivery:copy_ready",
        "status": "pass",
        "reason": "The quote is ready to copy and any private guidance is separate.",
        "citations": citations,
    }


def _passing_text_review(notes: str | None = None) -> dict[str, JSONValue]:
    return {
        "findings": [
            {
                "criterion_id": "feedback:1",
                "status": "pass",
                "reason": "The revised answer states the two supplied prices.",
                "citations": [
                    {
                        "evidence_id": "source:correction",
                        "modality": "text",
                        "quote": "$120 monthly and $1,440 total",
                    },
                    {
                        "evidence_id": "baseline:answer",
                        "modality": "text",
                        "quote": _BASELINE,
                    },
                    {
                        "evidence_id": "candidate:answer",
                        "modality": "text",
                        "quote": _REVISED,
                    },
                ],
            },
            _delivery_review(_REVISED, notes),
        ]
    }


def _latest_revision(
    db_path: Path, action_id: str
) -> VerifiedActionFeedbackReceipt | None:
    with closing(sqlite3.connect(db_path)) as connection:
        return load_latest_verified_action_feedback(
            connection, user_id=_USER, action_id=action_id
        )


@pytest.fixture
def result_client() -> Iterator[TestClient]:
    async def authenticate(token: str | None) -> str:
        if token not in {_USER, _OTHER_USER}:
            raise authentication_failed_exception()
        return token

    app = FastAPI()
    app.include_router(feedback_result_router)
    app.state.authenticate_request = authenticate
    with TestClient(app) as client:
        yield client


def test_feedback_worker_revises_privately_and_delivers_only_a_verified_result(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_classifications: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
    monkeypatch: pytest.MonkeyPatch,
    result_client: TestClient,
) -> None:
    initial = _submit("original", "Draft a quote I can send to a customer.")
    assert isinstance(initial, StartedActionMessageResult)
    assert not _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)
    # The Action tool bootstrap creates this layout during ordinary execution.
    resolve_action_storage_paths(
        db_path=runtime, user_id=_USER, action_id=initial.action_id
    ).workspace.mkdir(parents=True)
    event_id, _ = asyncio.run(_finish(runtime, initial, output=_BASELINE))
    feedback = _submit(
        "correction",
        _CORRECTION + " Ask me privately to confirm the recipient.",
        action_id=initial.action_id,
    )
    assert isinstance(feedback, StartedActionMessageResult)
    (delivery,) = _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)
    assert delivery.payload == {
        "action_id": initial.action_id,
        "feedback_step_id": feedback.user_step_id,
    }
    _feedback_tick(runtime, feedback_hook, connected=False)
    assert not _intake_worker(runtime)

    private_criterion = "Ask the requester privately to confirm the recipient."
    private_finding: JSONValue = {
        "criterion_id": "feedback:2",
        "status": "pass",
        "reason": "The requester-only question asks for the recipient.",
        "citations": [
            {
                "evidence_id": "source:correction",
                "modality": "text",
                "quote": "Ask me privately to confirm the recipient.",
            },
            {"evidence_id": "baseline:answer", "modality": "text", "quote": _BASELINE},
            {
                "evidence_id": "candidate:notes",
                "modality": "text",
                "quote": _REQUESTER_NOTE,
            },
        ],
    }
    passing_review = _passing_text_review(_REQUESTER_NOTE)
    passing_findings = passing_review["findings"]
    assert isinstance(passing_findings, list)
    passing_findings.append(private_finding)
    wrapped_answer = f"Summary: {_REVISED}\n\nDraft message\n{_REVISED}"
    wrapped_review = {
        "findings": [
            passing_findings[0],
            {
                **_delivery_review(wrapped_answer, _REQUESTER_NOTE),
                "status": "fail",
                "reason": "The requester would have to delete the overview and draft label.",
            },
            private_finding,
        ],
    }
    feedback_models.extend(
        (
            {
                "kind": "correction",
                "feedback_excerpt": "replace the vague price",
                "deficiency": "The draft names no price.",
                "criteria": [_CRITERION, private_criterion],
            },
            {"text": wrapped_answer, "notes": _REQUESTER_NOTE},
            wrapped_review,
            {"text": _REVISED, "notes": _REQUESTER_NOTE},
            passing_review,
        )
    )
    _feedback_tick(runtime, feedback_hook)
    # The intake must read the database it claimed even if a different default
    # is present in the process environment.
    unrelated_db = runtime.with_name("unrelated.db")
    with monkeypatch.context() as state:
        state.setenv("LOCAL_DB_PATH", str(unrelated_db))
        assert _intake_worker(runtime)
    assert not unrelated_db.exists()
    assert not feedback_models
    (classification,) = feedback_classifications
    assert classification["source_kind"] == "terminal"
    assert classification["original_result"] == _BASELINE
    prepared = _prepared_feedback(runtime)
    assert prepared == [
        (
            initial.action_id,
            {
                "feedback_step_id": feedback.user_step_id,
                "source_event_id": event_id,
                "feedback_excerpt": "replace the vague price",
                "deficiency": "The draft names no price.",
                "criteria": [_CRITERION, private_criterion],
            },
        )
    ]

    result_url = f"/v1/agents/users/{_USER}/actions/{initial.action_id}/feedback-result"
    assert result_client.get(result_url).status_code == 401
    response = result_client.get(
        result_url, headers={"Authorization": f"Bearer {_USER}"}
    )
    assert response.status_code == 200
    assert response.json()["answer"] == _REVISED
    assert response.json()["notes"] == _REQUESTER_NOTE
    assert response.json()["feedback_step_id"] == feedback.user_step_id
    denied = result_client.get(
        result_url, headers={"Authorization": f"Bearer {_OTHER_USER}"}
    )
    assert denied.status_code == 403
    assert _REQUESTER_NOTE not in denied.text

    # Replay the same durable notification after terminal completion.
    with closing(sqlite3.connect(runtime)) as connection, connection:
        record_event_for(
            connection,
            user_id=_USER,
            hook_ids=(_FEEDBACK_HOOK_ID,),
            event=ActionFeedbackRequested(initial.action_id, feedback.user_step_id),
            occurred_at=now_utc_iso(),
        )
    _feedback_tick(runtime, feedback_hook)
    assert not _intake_worker(runtime)
    assert _prepared_feedback(runtime) == prepared
    verified = _latest_revision(runtime, initial.action_id)
    assert verified is not None

    asyncio.run(_finish(runtime, feedback, output="The revised proposal."))
    _submit(
        "related-but-neutral", "Thank you, that works.", action_id=initial.action_id
    )
    feedback_models.append(
        {
            "kind": "unrelated",
            "feedback_excerpt": None,
            "deficiency": None,
            "criteria": None,
        }
    )
    _feedback_tick(runtime, feedback_hook)
    assert _intake_worker(runtime)
    assert not feedback_models
    assert _prepared_feedback(runtime) == prepared
    assert _latest_revision(runtime, initial.action_id) == verified


@pytest.mark.asyncio
async def test_quote_worker_uses_the_original_publication_after_the_action_finishes(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_classifications: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
    result_client: TestClient,
) -> None:
    initial, correction, source_event_id = await _adopt_quoted_correction(
        runtime, commentary=_BASELINE
    )
    evidence = _read(runtime, correction)
    assert evidence is not None
    assert (evidence.source_kind, evidence.source_event_id, evidence.source_text) == (
        "commentary",
        source_event_id,
        _BASELINE,
    )
    assert evidence.prior_request.content == "Write a proposal."
    assert evidence.prior_process_id == initial.process_id
    feedback_models.extend(
        (
            {
                "kind": "correction",
                "feedback_excerpt": "replace the vague price",
                "deficiency": "The draft names no price.",
                "criteria": [_CRITERION],
            },
            {"text": _REVISED},
            _passing_text_review(),
        )
    )
    _feedback_tick(runtime, feedback_hook)
    assert await asyncio.to_thread(_intake_worker, runtime)
    assert not feedback_models
    (classification,) = feedback_classifications
    assert classification["source_kind"] == "commentary"
    assert classification["original_result"] == _BASELINE
    receipt = _latest_revision(runtime, initial.action_id)
    assert receipt is not None
    assert (receipt.outcome.source_event_id, receipt.outcome.feedback_step_id) == (
        source_event_id,
        correction.user_step_id,
    )
    assert _prepared_feedback(runtime)[0][1]["source_event_id"] == source_event_id
    response = result_client.get(
        f"/v1/agents/users/{_USER}/actions/{initial.action_id}/feedback-result",
        headers={"Authorization": f"Bearer {_USER}"},
    )
    assert response.status_code == 200
    assert response.json()["answer"] == _REVISED
    assert any(
        event.name == "action.feedback_verified"
        and event.payload["process_id"] == receipt.process_id
        for event in _feedback_inbox(runtime).read("builtin.feedback_memory_update")
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "link",
    [
        "pantaray-file:///workspace/proposal.pdf",
        "[Draft](/workspace/proposal.pdf)",
        "[Draft](file:///workspace/proposal.pdf)",
        "[Draft](file:/workspace/proposal.pdf)",
    ],
)
async def test_quote_worker_does_not_verify_linked_drafts_without_frozen_bytes(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
    link: str,
) -> None:
    initial, _, _ = await _adopt_quoted_correction(
        runtime, commentary=f"{_BASELINE} See {link}."
    )
    _feedback_tick(runtime, feedback_hook)
    assert await asyncio.to_thread(_intake_worker, runtime)
    assert not _prepared_feedback(runtime)
    assert _latest_revision(runtime, initial.action_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["partial", "corrupt", "mixed-raw", "mixed-format"])
async def test_quote_worker_requires_the_complete_immutable_document_set_before_classifying(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_classifications: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    set_minimum_local_runtime_env(
        monkeypatch=monkeypatch, db_path=runtime, tmp_path=tmp_path
    )

    def produce_baseline(initial: StartedActionMessageResult) -> str:
        context = ensure_action_scratch_execution_context(
            db_path=runtime,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            user_id=_USER,
            action_id=initial.action_id,
            started_at=now_utc_iso(),
            allowed_tool_ids=(),
        )
        pdf = context.workspace_path / "report.pdf"
        pdf.write_bytes(_pdf(False))
        first_link = f"[Report]({_link(pdf)})"
        if fault == "partial":
            return f"{first_link} [Companion]({_link(pdf.with_suffix('.html'))})"
        if fault == "mixed-raw":
            return f"{first_link} [Companion]({pdf.with_suffix('.html')})"
        if fault == "mixed-format":
            csv = pdf.with_suffix(".csv")
            csv.write_text("label\ncover\n", encoding="utf-8")
            return f"{first_link} [Data]({_link(csv)})"
        return first_link

    initial, _, _ = await _adopt_quoted_correction(runtime, commentary=produce_baseline)
    storage = resolve_action_storage_paths(
        db_path=runtime, user_id=_USER, action_id=initial.action_id
    )
    snapshot = (
        storage.action_root
        / "feedback-artifacts"
        / f"event-{commentary_artifact_snapshot_key('quoted-draft')}"
    )
    assert (snapshot / "manifest.json").is_file()
    if fault == "corrupt":
        (snapshot / "artifact-0.bin").write_bytes(b"unverified bytes")

    _feedback_tick(runtime, feedback_hook)
    assert await asyncio.to_thread(_intake_worker, runtime)
    assert not feedback_classifications
    assert not _prepared_feedback(runtime)
    assert _latest_revision(runtime, initial.action_id) is None


@pytest.mark.asyncio
async def test_quote_worker_does_not_fall_back_when_the_publication_disappears(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
) -> None:
    initial, correction, _ = await _adopt_quoted_correction(
        runtime, commentary=_BASELINE
    )
    # This second quote is accepted after a successful terminal now exists.
    # A fallback would be able to revise that terminal as an ordinary follow-up.
    after_terminal = _submit(
        "second-correction",
        _CORRECTION,
        action_id=initial.action_id,
        feedback_source_step_id="quoted-draft",
    )
    assert isinstance(after_terminal, StartedActionMessageResult)
    with closing(sqlite3.connect(runtime)) as connection, connection:
        connection.execute(
            "DELETE FROM process_events WHERE process_id = ? AND event_name = 'action_step'",
            (initial.process_id,),
        )
    assert _read(runtime, correction) is None
    assert _read(runtime, after_terminal) is None
    _feedback_tick(runtime, feedback_hook)
    _feedback_tick(runtime, feedback_hook)
    assert not await asyncio.to_thread(_intake_worker, runtime)
    assert _latest_revision(runtime, initial.action_id) is None


@pytest.mark.parametrize("valid_source", [True, False])
def test_feedback_worker_resumes_a_persisted_brief_without_classifying(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
    valid_source: bool,
) -> None:
    initial = _submit("original", "Write a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    resolve_action_storage_paths(
        db_path=runtime, user_id=_USER, action_id=initial.action_id
    ).workspace.mkdir(parents=True)
    event_id, _ = asyncio.run(_finish(runtime, initial, output=_BASELINE))
    feedback = _submit("correction", _CORRECTION, action_id=initial.action_id)
    assert isinstance(feedback, StartedActionMessageResult)
    _feedback_tick(runtime, feedback_hook)
    with closing(sqlite3.connect(runtime)) as connection, connection:
        (process_id,) = connection.execute(
            "SELECT process_id FROM jobs WHERE job_type = ?",
            (LOCAL_ACTION_FEEDBACK_JOB_TYPE,),
        ).fetchone()
        append_process_event_in_connection(
            connection=connection,
            process_id=process_id,
            event_name=ACTION_FEEDBACK_PREPARED_EVENT,
            payload={
                "feedback_step_id": feedback.user_step_id,
                "prior_terminal_event_id": event_id
                if valid_source
                else "different-result",
                "feedback_excerpt": "replace the vague price",
                "deficiency": "The draft names no price.",
                "criteria": [_CRITERION],
            },
            created_at=now_utc_iso(),
        )

    if not valid_source:
        with pytest.raises(LocalJobExecutionError, match="ActionFeedbackDecisionError"):
            _intake_worker(runtime)
        assert _latest_revision(runtime, initial.action_id) is None
        return
    feedback_models.extend(({"text": _REVISED}, _passing_text_review()))
    assert _intake_worker(runtime)
    assert not feedback_models
    assert len(_prepared_feedback(runtime)) == 1
    assert _latest_revision(runtime, initial.action_id) is not None


def test_informal_style_reference_binds_to_one_previously_rendered_path() -> None:
    paths = (
        "/workspace/reference/Référence v4.2.pdf",
        "/workspace/reference/Référence v4.1.pdf",
    )
    user = ("Match the usual standard deck.",)
    assert (
        ground_feedback_reference_hint(
            "Référence v4.2.pdf", user_texts=user, drawn_paths=paths
        )
        == paths[0]
    )
    assert (
        ground_feedback_reference_hint(
            "Référence v4.2.pdf",
            user_texts=user,
            drawn_paths=(*paths, "/workspace/other/Référence v4.2.pdf"),
        )
        is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_kind", "style_mode"),
    [
        ("terminal", "none"),
        ("commentary", "none"),
        pytest.param(
            "terminal",
            "reference",
            marks=pytest.mark.skipif(
                sys.platform != "darwin",
                reason="the registered-folder glob tool requires sandbox-exec",
            ),
        ),
        ("terminal", "revoked"),
    ],
)
async def test_feedback_worker_delivers_exact_reviewed_pdf_and_html(
    runtime: Path,
    feedback_hook: HookDefinition,
    feedback_models: list[dict[str, JSONValue]],
    result_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_kind: str,
    style_mode: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    set_minimum_local_runtime_env(
        monkeypatch=monkeypatch, db_path=runtime, tmp_path=tmp_path
    )
    artifact_root = read_local_runtime_artifact_root()
    artifact_root.mkdir()
    reference_pdf = _pdf(True)
    reference_path = (
        tmp_path_factory.mktemp("feedback-reference-library")
        / "Standard Briefing v4.2.pdf"
    )
    feedback = "Use a green cover."
    reference_hint = None
    if style_mode != "none":
        reference_path.write_bytes(reference_pdf)
        (reference_path.parent / "Standard Briefing v4.1.pdf").write_bytes(_pdf(False))
        now = now_utc_iso()
        project = create_workspace_project(
            db_path=runtime,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            user_id=_USER,
            display_name="Reference library",
            organization_ids=(),
            now=now,
        )
        folder = create_workspace_folder(
            db_path=runtime,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            user_id=_USER,
            display_name="Templates",
            real_path=reference_path.parent,
            organization_ids=(),
            project_ids=(project.project_id,),
            now=now,
        )
        reference_hint = (
            reference_path.name if style_mode == "reference" else str(reference_path)
        )
        feedback = f"Match the appearance of {reference_hint}."

    def produce_baseline(initial: StartedActionMessageResult) -> str:
        context = ensure_action_scratch_execution_context(
            db_path=runtime,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            user_id=_USER,
            action_id=initial.action_id,
            started_at=now_utc_iso(),
            allowed_tool_ids=(),
        )
        pdf = context.workspace_path / "report.pdf"
        html = context.workspace_path / "source.html"
        pdf.write_bytes(_pdf(False))
        html.write_text(_html(False))
        return f"[PDF]({_link(pdf)})\n[HTML]({_link(html)})"

    if source_kind == "commentary":
        initial, correction, source_event_id = await _adopt_quoted_correction(
            runtime, commentary=produce_baseline, correction_text=feedback
        )
        workspace = resolve_action_storage_paths(
            db_path=runtime, user_id=_USER, action_id=initial.action_id
        ).workspace
        (workspace / "report.pdf").write_bytes(_pdf(True))
        (workspace / "source.html").write_text(_html(True), encoding="utf-8")
    else:
        initial = _submit("original", "Produce the report in PDF and standalone HTML.")
        assert isinstance(initial, StartedActionMessageResult)
        source_event_id, _ = await _finish(
            runtime, initial, output=lambda: produce_baseline(initial)
        )
        correction = _submit("correction", feedback, action_id=initial.action_id)
        assert isinstance(correction, StartedActionMessageResult)
    if style_mode == "reference":
        # A close but different version cannot satisfy a selected version.
        reference_path.with_name("Standard Briefing v4.20.pdf").write_bytes(_pdf(False))
        reference = partial(
            load_feedback_visual_reference,
            db_path=runtime,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            user_id=_USER,
            action_id=initial.action_id,
        )
        assert reference(hint="v4.2").pdf == reference_pdf
        duplicate = reference_path.parent / "archive" / reference_path.name
        duplicate.parent.mkdir()
        duplicate.write_bytes(_pdf(False))
        with pytest.raises(ActionFeedbackDocumentEvidenceError, match="ambiguous"):
            reference(hint=reference_path.name)
        duplicate.unlink()
    if style_mode == "revoked":
        with closing(sqlite3.connect(runtime)) as connection, connection:
            connection.execute(
                "UPDATE workspace_folders SET status = 'inactive' WHERE folder_id = ?",
                (folder.folder_id,),
            )
    _feedback_tick(runtime, feedback_hook)
    reviewed_visuals: set[str] = set()
    maker_sources: dict[str, bytes] = {}
    reference_id = f"reference:{hashlib.sha256(reference_pdf).hexdigest()}:page:1"

    async def generate_content(
        *, contents: list[str | dict[str, object]], config: GenerateContentConfig
    ) -> object:
        request = config.tool_use
        assert request is not None
        prompt = "".join(part for part in contents if isinstance(part, str))
        arguments: dict[str, JSONValue]
        if isinstance(request, LlmActionTurnRequest):
            assert config.inference_profile == ACTION_EXECUTING_PROFILE_ID
            assert style_mode != "revoked"
            if style_mode == "reference":
                assert request.conversation is not None
                for part in contents:
                    if isinstance(part, dict):
                        file_data = part["file_data"]
                        assert isinstance(file_data, dict)
                        maker_sources[file_data["application_ref"]] = (
                            prepare_content_file(
                                file_data=file_data, user_id=_USER
                            ).payload
                        )
                assert reference_path.name in request.conversation[0].model_dump_json()
                assert maker_sources
            _, details = prompt.split("\n", 1)
            context = json.loads(details)
            candidate = Path(context["candidate_folder"])
            assert [Path(path).read_bytes() for path in context["fixed_inputs"]] == [
                _pdf(False),
                _html(False).encode("utf-8"),
            ]
            if not (candidate / "source.html").exists():
                name = "apply_patch"
                arguments = {
                    "changes": [
                        {
                            "op": "add",
                            "path": "source.html",
                            "new_lines": [_html(True)],
                            "trailing_newline": False,
                        }
                    ]
                }
            elif not (candidate / "report.pdf").exists():
                name = "save_html_as_pdf"
                arguments = {
                    "path": str(candidate / "source.html"),
                    "pdf_path": "report.pdf",
                }
            else:
                name = "stage_feedback_documents"
                arguments = {"paths": ["report.pdf", "source.html"]}
            return SimpleNamespace(
                action_turn=LlmActionTurnResponse(
                    mode="action_turn",
                    messages=[],
                    calls=[LlmToolCall(name=name, call_id=name, arguments=arguments)],
                )
            )
        assert config.inference_profile == SUGGESTION_PROFILE_ID
        name = request.tools[0].name
        if name == "submit_action_feedback":
            assert json.loads(prompt.split("\n", 1)[1])["source_kind"] == source_kind
            arguments = {
                "kind": "correction",
                "reference_hint": reference_hint,
                "feedback_excerpt": feedback,
                "deficiency": "The cover was red.",
                "criteria": [feedback],
            }
        else:
            assert name == "submit_quality_review"
            assert request.conversation is None
            assert _latest_revision(runtime, initial.action_id) is None
            query = json.loads(
                prompt.split("Acceptance criteria and evidence units\n", 1)[1]
            )
            units = {item["evidence_id"]: item for item in query["evidence"]}
            images = {}
            for part in contents:
                if isinstance(part, str):
                    continue
                file_data = part["file_data"]
                assert isinstance(file_data, dict)
                prepared = prepare_content_file(file_data=file_data, user_id=_USER)
                images[file_data["application_ref"]] = prepared.payload
            findings: list[JSONValue] = []
            for criterion in query["criteria"]:
                citations: list[JSONValue] = []
                if style_mode == "reference" and criterion["criterion_id"].startswith(
                    "layout:"
                ):
                    assert {
                        "role": "source",
                        "modality": "visual",
                        "required_ids": [],
                    } in criterion["requires"]
                    image_ref = units[reference_id]["image_ref"]
                    assert images[image_ref] == maker_sources[image_ref]
                for need in criterion["requires"]:
                    for evidence_id in need["required_ids"] or [reference_id]:
                        unit = units[evidence_id]
                        quote = None
                        if need["modality"] == "visual":
                            screenshot = Image.open(
                                BytesIO(images[unit["image_ref"]])
                            ).convert("RGB")
                            red, green, _ = screenshot.getpixel(
                                (screenshot.width // 12, screenshot.height * 11 // 12)
                            )
                            assert green > red
                            reviewed_visuals.add(evidence_id)
                        else:
                            quote = unit["text"].strip().splitlines()[-1]
                            if need["role"] == "baseline":
                                assert "Red cover" in quote
                            elif need["role"] == "candidate":
                                assert "Green cover" in quote
                        citations.append(
                            {
                                "evidence_id": evidence_id,
                                "modality": need["modality"],
                                "quote": quote,
                            }
                        )
                findings.append(
                    {
                        "criterion_id": criterion["criterion_id"],
                        "status": "pass",
                        "reason": "The reviewed page uses a green cover.",
                        "citations": citations,
                    }
                )
            arguments = {"findings": findings}
        return SimpleNamespace(
            tool_calls=(LlmToolCall(name=name, call_id=name, arguments=arguments),)
        )

    monkeypatch.setattr(
        "pantaray_agents.dependencies.get_llm_client",
        lambda: SimpleNamespace(
            aio=SimpleNamespace(
                models=SimpleNamespace(generate_content=generate_content)
            )
        ),
    )
    with desktop_session() as desktop:
        server = asyncio.create_task(_PrintingDesktop(desktop, artifact_root).serve())
        try:
            assert await asyncio.to_thread(_intake_worker, runtime)
        finally:
            server.cancel()
            with suppress(asyncio.CancelledError):
                await server

    if style_mode == "revoked":
        assert _latest_revision(runtime, initial.action_id) is None
        assert not _feedback_inbox(runtime).read("builtin.feedback_memory_update")
        return
    assert reviewed_visuals == {
        "candidate:1:page:1",
        "candidate:2:print:page:1",
        "candidate:2:screen:1",
        "candidate:2:screen:2",
        *((reference_id,) if style_mode == "reference" else ()),
    }
    url = f"/v1/agents/users/{_USER}/actions/{initial.action_id}/feedback-result"
    headers = {"Authorization": f"Bearer {_USER}"}
    response = result_client.get(url, headers=headers)
    assert response.status_code == 200
    result = response.json()
    assert result["feedback_step_id"] == correction.user_step_id
    receipt = _latest_revision(runtime, initial.action_id)
    assert receipt is not None and receipt.outcome.source_event_id == source_event_id
    assert any(
        event.name == "action.feedback_verified"
        and event.payload["process_id"] == receipt.process_id
        for event in _feedback_inbox(runtime).read("builtin.feedback_memory_update")
    )
    assert [item["name"] for item in result["files"]] == ["report.pdf", "source.html"]
    for item in result["files"]:
        index = item["file_index"]
        download = result_client.get(
            f"{url}/{result['process_id']}/files/{index}", headers=headers
        )
        assert download.status_code == 200
        if item["name"] == "report.pdf":
            assert download.content == _pdf(True)
        else:
            assert download.text == _html(True)
    original_workspace = resolve_action_storage_paths(
        db_path=runtime, user_id=_USER, action_id=initial.action_id
    ).workspace
    workspace_has_new_version = source_kind == "commentary"
    assert (original_workspace / "report.pdf").read_bytes() == _pdf(
        workspace_has_new_version
    )
    assert (original_workspace / "source.html").read_text() == _html(
        workspace_has_new_version
    )
    with closing(sqlite3.connect(runtime)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM todo_items").fetchone() == (0,)


@pytest.mark.asyncio
async def test_feedback_withholds_a_deck_revision_without_its_visual_reference(
    runtime: Path,
    feedback_hook: HookDefinition,
    feedback_models: list[dict[str, JSONValue]],
    feedback_classifications: list[dict[str, JSONValue]],
    result_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_minimum_local_runtime_env(
        monkeypatch=monkeypatch, db_path=runtime, tmp_path=tmp_path
    )
    read_local_runtime_artifact_root().mkdir()
    style_condition = "Match the design of the Standard Briefing template deck."
    created_at = now_utc_iso()
    original_request = "Create a briefing deck."
    suggestion_id = "briefing-suggestion"
    with closing(sqlite3.connect(runtime)) as connection, connection:
        connection.execute(
            """
            INSERT INTO agent_suggestions(
                suggestion_id, user_id, status, has_suggestion, interaction_contract,
                answer, created_at, updated_at
            ) VALUES (?, ?, 'success', 1, 'action_offer', ?, ?, ?)
            """,
            (suggestion_id, _USER, original_request, created_at, created_at),
        )
    initial = submit_action_message(
        SubmitActionMessageCommand(
            user_id=_USER,
            target=NewActionTarget(suggestion_id=suggestion_id),
            message=ActionUserMessageInput(
                message_id="original",
                content=original_request,
                supplement=style_condition,
                suggestion_approval=SuggestionApprovalInput(
                    suggestion_id=suggestion_id, approved_at=created_at
                ),
            ),
        )
    )
    assert isinstance(initial, StartedActionMessageResult)

    def produce_baseline() -> str:
        context = ensure_action_scratch_execution_context(
            db_path=runtime,
            busy_timeout_ms=_BUSY_TIMEOUT_MS,
            user_id=_USER,
            action_id=initial.action_id,
            started_at=now_utc_iso(),
            allowed_tool_ids=(),
        )
        document = context.workspace_path / "briefing.pdf"
        document.write_bytes(_pdf(False))
        return f"[Briefing deck]({_link(document)})"

    await _finish(runtime, initial, output=produce_baseline)
    scope_correction = "Change the agenda from four sessions to two."
    _submit("correction", scope_correction, action_id=initial.action_id)
    feedback_models.append(
        {
            "kind": "missing_visual_reference",
            "feedback_excerpt": None,
            "deficiency": None,
            "criteria": None,
        }
    )
    _feedback_tick(runtime, feedback_hook)
    assert await asyncio.to_thread(_intake_worker, runtime)
    assert not feedback_models
    (classification,) = feedback_classifications
    assert classification["source_kind"] == "terminal"
    assert "briefing.pdf" in str(classification["original_result"])
    assert style_condition in str(classification["original_request"])
    assert scope_correction in str(classification["user_followup"])
    assert not _prepared_feedback(runtime)
    assert _latest_revision(runtime, initial.action_id) is None
    assert not _feedback_inbox(runtime).read("builtin.feedback_memory_update")
    storage = resolve_action_storage_paths(
        db_path=runtime, user_id=_USER, action_id=initial.action_id
    )
    assert not (storage.action_root / "feedback-results").exists()
    assert (
        result_client.get(
            f"/v1/agents/users/{_USER}/actions/{initial.action_id}/feedback-result",
            headers={"Authorization": f"Bearer {_USER}"},
        ).status_code
        == 404
    )


def test_feedback_worker_withholds_without_a_result_package(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
    result_client: TestClient,
) -> None:
    initial = _submit("original", "Draft a quote.")
    assert isinstance(initial, StartedActionMessageResult)
    asyncio.run(_finish(runtime, initial, output=_BASELINE))
    _submit("correction", "Use a confirmed price.", action_id=initial.action_id)
    _feedback_tick(runtime, feedback_hook)
    feedback_models.extend(
        (
            {
                "kind": "correction",
                "feedback_excerpt": "Use a confirmed price.",
                "deficiency": "The draft has no confirmed price.",
                "criteria": ["State the confirmed price."],
            },
            {"text": None, "notes": None},
        )
    )

    assert _intake_worker(runtime)
    assert not feedback_models
    assert _latest_revision(runtime, initial.action_id) is None
    storage = resolve_action_storage_paths(
        db_path=runtime, user_id=_USER, action_id=initial.action_id
    )
    assert not (storage.action_root / "feedback-results").exists()
    response = result_client.get(
        f"/v1/agents/users/{_USER}/actions/{initial.action_id}/feedback-result",
        headers={"Authorization": f"Bearer {_USER}"},
    )
    assert response.status_code == 404


@pytest.mark.parametrize("missing_notes_review", [False, True])
def test_feedback_worker_keeps_an_unsubstantiated_verdict_private(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
    missing_notes_review: bool,
) -> None:
    initial = _submit("original", "Write a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    asyncio.run(_finish(runtime, initial, output=_BASELINE))
    _submit("correction", _CORRECTION, action_id=initial.action_id)
    _feedback_tick(runtime, feedback_hook)
    feedback_models.extend(
        (
            {
                "kind": "correction",
                "feedback_excerpt": "replace the vague price",
                "deficiency": "The draft names no price.",
                "criteria": [_CRITERION],
            },
            {"text": _REVISED, "notes": _REQUESTER_NOTE}
            if missing_notes_review
            else {"text": "The fee will be confirmed later."},
            # Notes require their own citations, and quoted amounts must exist.
            _passing_text_review(),
        )
    )

    feedback_models.append(_passing_text_review())

    with pytest.raises(LocalJobExecutionError, match="QualityReviewError"):
        _intake_worker(runtime)
    assert not feedback_models
    assert _latest_revision(runtime, initial.action_id) is None


def test_feedback_intake_discards_missing_baseline_without_running_model(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
) -> None:
    initial = _submit("original", "Write a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    asyncio.run(_finish(runtime, initial, output=None))
    _submit("retry", "Please try it again.", action_id=initial.action_id)
    _feedback_tick(runtime, feedback_hook)
    assert not _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)
    assert not _intake_worker(runtime)


def test_feedback_intake_rejects_an_invented_user_excerpt(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
) -> None:
    initial = _submit("original", "Write a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    asyncio.run(_finish(runtime, initial, output="The price depends."))
    _submit(
        "correction", "Please be specific about pricing.", action_id=initial.action_id
    )
    feedback_models.append(
        {
            "kind": "correction",
            "feedback_excerpt": "Make delivery two days sooner.",
            "deficiency": "No delivery date is given.",
            "criteria": ["Name the new delivery date."],
        }
    )
    _feedback_tick(runtime, feedback_hook)
    with pytest.raises(LocalJobExecutionError, match="ActionFeedbackDecisionError"):
        _intake_worker(runtime)
    assert not _prepared_feedback(runtime)


def test_failed_send_rolls_back_feedback_inbox_and_can_be_retried(
    runtime: Path,
    feedback_hook: HookDefinition,
) -> None:
    initial = _submit("original", "Write a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    asyncio.run(_finish(runtime, initial, output="The price depends."))
    with closing(sqlite3.connect(runtime)) as connection, connection:
        # Fail the Action submission after it inserts the inbox row.
        connection.execute(
            """
            CREATE TRIGGER fail_feedback_adoption
            AFTER INSERT ON hook_inbox
            WHEN NEW.hook_id = 'builtin.action_feedback'
            BEGIN SELECT RAISE(ABORT, 'disk write failed'); END
            """
        )
    with pytest.raises(sqlite3.IntegrityError, match="disk write failed"):
        _submit(
            "retryable-event", "Please name the price.", action_id=initial.action_id
        )
    assert not _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)

    with closing(sqlite3.connect(runtime)) as connection, connection:
        connection.execute("DROP TRIGGER fail_feedback_adoption")
    result = _submit(
        "retryable-event", "Please name the price.", action_id=initial.action_id
    )
    assert isinstance(result, StartedActionMessageResult)
    (delivery,) = _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)
    assert delivery.payload["feedback_step_id"] == result.user_step_id


def test_deleting_an_action_removes_its_unprocessed_feedback(
    runtime: Path, feedback_hook: HookDefinition
) -> None:
    initial = _submit("original", "Write a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    asyncio.run(_finish(runtime, initial, output="The price depends."))
    feedback = _submit(
        "correction", "Please name the price.", action_id=initial.action_id
    )
    assert isinstance(feedback, StartedActionMessageResult)
    asyncio.run(_finish(runtime, feedback, output="Revised proposal."))
    assert _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)

    delete_history_item(
        db_path=runtime,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        artifact_root=runtime.parent / "artifacts",
        user_id=_USER,
        kind="conversation",
        item_id=initial.action_id,
    )

    assert not _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)


def test_unregistered_feedback_hook_creates_no_inbox_delivery(
    runtime: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "pantaray_agents.local_runtime.hooks.inbox.builtin_hooks",
        lambda: tuple(hook for hook in builtin_hooks() if hook.id != _FEEDBACK_HOOK_ID),
    )
    initial = _submit("original", "Write a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    asyncio.run(_finish(runtime, initial, output="The price depends."))
    followup = _submit(
        "correction", "Please name the price.", action_id=initial.action_id
    )
    assert isinstance(followup, StartedActionMessageResult)
    with closing(sqlite3.connect(runtime)) as connection:
        assert (
            connection.execute(
                "SELECT 1 FROM hook_inbox WHERE event_name = ?",
                (ActionFeedbackRequested.NAME,),
            ).fetchone()
            is None
        )

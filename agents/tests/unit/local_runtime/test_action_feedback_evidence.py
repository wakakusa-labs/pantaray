from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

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
from pantaray_agents.hooks.definitions import (
    HookDefinition,
    RunJob,
    load_hook_definitions,
)
from pantaray_agents.hooks.engine import run_hook_tick
from pantaray_agents.local_runtime.action_conversation.history_deletion import (
    delete_history_item,
)
from pantaray_agents.local_runtime.hooks.builtin import (
    GATE_NAMES,
    PREDICATE_NAMES,
    _validate_run,
    builtin_hooks,
)
from pantaray_agents.local_runtime.hooks.events import (
    EVENT_NAMES,
    ActionFeedbackRequested,
)
from pantaray_agents.local_runtime.hooks.inbox import SqliteHookInbox, record_event_for
from pantaray_agents.local_runtime.hooks.jobs import enqueue_hook_job, run_is_active
from pantaray_agents.local_runtime.hooks.states import SqliteHookStateStore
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
from pantaray_agents.local_runtime.runtime.job_types import (
    LOCAL_ACTION_FEEDBACK_JOB_TYPE,
)
from pantaray_agents.local_runtime.runtime.local_worker import (
    LocalJobExecutionError,
    build_default_local_worker_specs,
    run_next_local_job,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.users import ensure_user_row
from pantaray_agents.schema.agent.action import RuntimeStateCheckpointPayload
from pantaray_agents.schema.agent.action_message import ActionUserMessageInput
from pantaray_agents.tasks.internal_jobs.action_feedback import (
    ACTION_FEEDBACK_PREPARED_EVENT,
)
from pantaray_agents.utils.llm_types import GenerateContentConfig
from pantaray_llm.contracts.json_value import JSONValue
from pantaray_llm.contracts.tool_use import LlmToolCall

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
def feedback_hook(monkeypatch: pytest.MonkeyPatch) -> HookDefinition:
    (hook,) = load_hook_definitions(
        """
        [[hooks]]
        id = "builtin.action_feedback"
        trigger = { on = ["action.feedback_requested"] }
        deliver = { immediate = ["action.feedback_requested"], collapse = "all" }
        requires = ["owner_settled", "background_can_send"]
        run = { job = "review_action_feedback" }
        """,
        gate_names=GATE_NAMES,
        event_names=EVENT_NAMES,
        predicate_names=PREDICATE_NAMES,
        validate_run=_validate_run,
    )
    monkeypatch.setattr(
        "pantaray_agents.local_runtime.hooks.inbox.builtin_hooks",
        lambda: (*builtin_hooks(), hook),
    )
    return hook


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
def feedback_models(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, JSONValue]]:
    """Run the real native-tool request through a stub provider."""
    replies: list[dict[str, JSONValue]] = []

    async def generate_content(
        *, contents: object, config: GenerateContentConfig
    ) -> object:
        assert isinstance(contents, list) and contents
        assert config.tool_use is not None
        return SimpleNamespace(
            tool_calls=(
                LlmToolCall(
                    call_id="review",
                    name=config.tool_use.tools[0].name,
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


def test_feedback_intake_runs_after_send_and_prepares_a_correction_once(
    runtime: Path,
    feedback_models: list[dict[str, JSONValue]],
    feedback_hook: HookDefinition,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial = _submit("original", "Write a proposal.")
    assert isinstance(initial, StartedActionMessageResult)
    assert not _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)
    event_id, _ = asyncio.run(_finish(runtime, initial, output="The price depends."))
    message = "Please replace the vague price with monthly and total figures."
    feedback = _submit("correction", message, action_id=initial.action_id)
    assert isinstance(feedback, StartedActionMessageResult)
    (delivery,) = _feedback_inbox(runtime).read(_FEEDBACK_HOOK_ID)
    assert delivery.payload == {
        "action_id": initial.action_id,
        "feedback_step_id": feedback.user_step_id,
    }
    _feedback_tick(runtime, feedback_hook, connected=False)
    assert not _intake_worker(runtime)

    feedback_models.append(
        {
            "kind": "correction",
            "feedback_excerpt": "replace the vague price",
            "deficiency": "The draft names no price.",
            "criteria": ["State figures for a month and for the whole proposal."],
        }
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
    prepared = _prepared_feedback(runtime)
    assert prepared == [
        (
            initial.action_id,
            {
                "feedback_step_id": feedback.user_step_id,
                "prior_terminal_event_id": event_id,
                "feedback_excerpt": "replace the vague price",
                "deficiency": "The draft names no price.",
                "criteria": ["State figures for a month and for the whole proposal."],
            },
        )
    ]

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


def test_unregistered_feedback_hook_creates_no_inbox_delivery(runtime: Path) -> None:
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

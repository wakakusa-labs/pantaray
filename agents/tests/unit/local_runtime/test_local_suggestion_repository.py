from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from pantaray_agents import todo_ux_feature
from pantaray_agents.action_status import FinalizeActionTerminalCommand
from pantaray_agents.local_runtime.agent_state import LocalSuggestionRepository
from pantaray_agents.local_runtime.agent_state import (
    suggestion_repository as suggestion_repository_module,
)
from pantaray_agents.local_runtime.runtime.identity import (
    register_logged_out_owner,
    reset_logged_out_owner,
)
from pantaray_agents.local_runtime.storage.migrations import (
    load_default_migrations,
)
from pantaray_agents.local_runtime.todos.clock import TodoClock
from pantaray_agents.local_runtime.todos.display import (
    HandedOver,
    Partial,
    Waiting,
    display_state,
)
from pantaray_agents.local_runtime.todos.model import (
    SuggestionConversation,
    SuggestionOrigin,
    TodoCheck,
)
from pantaray_agents.local_runtime.todos.reads import read_todo
from pantaray_agents.local_runtime.todos.writes import (
    open_suggestion_todo,
    set_todo_check,
    suggestion_todo_id,
)
from pantaray_agents.schema.agent.base import StatusType
from pantaray_agents.schema.agent.suggestion import (
    SuggestionAgentResponse,
    SuggestionFollowup,
    SuggestionTargetContext,
    SuggestionTodo,
)

from .migrated_db import prepare_test_database

BUSY_TIMEOUT_MS = 1_000
USER_ID = "user-1"
SUGGESTION_ID = "sug-1"


class _ActivityRepositoryStub:
    async def get_recent_activity_logs(
        self,
        *,
        user_id: str,
        limit: int,
    ) -> SimpleNamespace:
        return SimpleNamespace(data=[], error=None)


def _bootstrap_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=load_default_migrations(),
    )
    with sqlite3.connect(db_path) as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO users(
                    user_id,
                    ui_language,
                    created_at,
                    updated_at
                ) VALUES (?, 'ja', '2026-03-24T00:00:00Z', '2026-03-24T00:00:00Z')
                """,
                (USER_ID,),
            )
    return db_path


def _repo(db_path: Path) -> LocalSuggestionRepository:
    return LocalSuggestionRepository(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        activity_repository=_ActivityRepositoryStub(),
    )


def _success_response(*, answer: str) -> SuggestionAgentResponse:
    return SuggestionAgentResponse(
        suggestion_id=SUGGESTION_ID,
        user_id=USER_ID,
        created_at="2026-03-24T00:00:00Z",
        answer=answer,
        thinking="thinking",
        suggestion_summary="summary",
        target_context={
            "organization_name": "Wakakusa",
            "project_name": "Pantaray",
        },
        status=StatusType.SUCCESS,
        has_suggestion=True,
        interaction_contract="action_offer",
        todo=SuggestionTodo(
            text="Reply",
            outcome="continue",
            note="Not sent yet.",
            due_on=date(2026, 12, 31),
            completion="work",
        ),
    )


def _message_only_response(*, answer: str) -> SuggestionAgentResponse:
    return SuggestionAgentResponse(
        suggestion_id=SUGGESTION_ID,
        user_id=USER_ID,
        created_at="2026-03-24T00:00:00Z",
        answer=answer,
        thinking="thinking",
        status=StatusType.SUCCESS,
        has_suggestion=True,
        interaction_contract="message_only",
        todo=SuggestionTodo(
            text="Read the notice",
            outcome="open",
            note=None,
            due_on=date(2026, 12, 31),
            completion="work",
        ),
    )


@pytest.mark.asyncio
async def test_save_suggestion_run_step_overwrites_processing_with_terminal_state(
    tmp_path: Path,
) -> None:
    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)
    created = await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at="2026-03-24T00:00:00Z",
    )
    assert created.error is None

    processing = await repo.save_suggestion_run_step(
        suggestion_id=SUGGESTION_ID,
        step_number=2,
        step_kind="tool",
        status="processing",
        tool_name="memory_search",
        tool_call_envelope={
            "tool_id": "memory_search",
            "reason": None,
            "args": {
                "hypothesis": "shared contract mismatch",
                "evidence_goal": "disconfirm",
            },
        },
    )
    assert processing.error is None

    completed = await repo.save_suggestion_run_step(
        suggestion_id=SUGGESTION_ID,
        step_number=2,
        step_kind="tool",
        status="success",
        tool_name="memory_search",
        tool_call_envelope={
            "tool_id": "memory_search",
            "reason": None,
            "args": {
                "hypothesis": "shared contract mismatch",
                "evidence_goal": "disconfirm",
            },
        },
        tool_output={"status": "success", "results": []},
    )

    assert completed.error is None
    assert completed.data is not None
    assert completed.data["status"] == "success"
    assert completed.data["tool_name"] == "memory_search"
    assert "disconfirm" in completed.data["tool_input_json"]
    assert completed.data["tool_output_json"] == '{"status":"success","results":[]}'


@pytest.mark.asyncio
async def test_mark_user_reaction_normalizes_dismiss_to_stored_rejected(
    tmp_path: Path,
) -> None:
    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)

    created = await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at="2026-03-24T00:00:00Z",
    )
    assert created.error is None
    saved = await repo.save_suggestion(
        _success_response(answer="action offer"),
        prompt_name="suggestion",
        prompt_version="1.0",
        prompt_text="prompt",
        response_text="response",
    )
    assert saved.error is None

    result = await repo.mark_user_reaction(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        user_reaction="dismiss",
        rejected_at="2026-03-24T00:00:01Z",
    )

    assert result.error is None
    assert result.data is not None
    assert result.data["user_reaction"] == "rejected"
    assert result.data["rejected_at"] == "2026-03-24T00:00:01Z"
    # The dismissal reaches the Memory update inbox; taking it back does not.
    await repo.mark_user_reaction(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, user_reaction="accepted"
    )
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT event_name, payload_json, occurred_at FROM hook_inbox"
            " WHERE hook_id = 'builtin.memory_update'"
        ).fetchall() == [
            (
                "suggestion.dismissed",
                f'{{"suggestion_id": "{SUGGESTION_ID}"}}',
                "2026-03-24T00:00:01Z",
            )
        ]


@pytest.mark.asyncio
async def test_create_processing_suggestion_row_preserves_existing_terminal_row(
    tmp_path: Path,
) -> None:
    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)

    created = await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at="2026-03-24T00:00:00Z",
    )
    assert created.error is None

    saved = await repo.save_suggestion(
        _success_response(answer="first"),
        prompt_name="suggestion",
        prompt_version="1.0",
        prompt_text="prompt",
        response_text="response",
    )
    assert saved.error is None

    duplicate = await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at="2026-03-24T00:10:00Z",
    )

    assert duplicate.error is None
    assert duplicate.data is not None
    assert duplicate.data["status"] == "success"
    assert duplicate.data["answer"] == "first"
    assert duplicate.data["created_at"] == "2026-03-24T00:00:00Z"
    assert duplicate.data["has_suggestion"] is True


@pytest.mark.asyncio
async def test_save_suggestion_persists_action_handoff_context(tmp_path: Path) -> None:
    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)

    created = await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at="2026-03-24T00:00:00Z",
    )
    assert created.error is None

    saved = await repo.save_suggestion(
        _success_response(answer="handoff"),
        prompt_name="suggestion",
        prompt_version="1.0",
        prompt_text="prompt",
        response_text="response",
    )

    assert saved.error is None
    assert saved.data is not None
    assert saved.data["suggestion_summary"] == "summary"
    assert saved.data["target_context_json"] == {
        "organization_name": "Wakakusa",
        "project_name": "Pantaray",
    }


@pytest.mark.asyncio
async def test_get_suggestion_normalizes_sqlite_boolean_flags(tmp_path: Path) -> None:
    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)

    with sqlite3.connect(db_path) as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO agent_suggestions(
                    suggestion_id,
                    user_id,
                    status,
                    answer,
                    prompt_name,
                    prompt_version,
                    has_suggestion,
                    interaction_contract,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    SUGGESTION_ID,
                    USER_ID,
                    "success",
                    "normalized",
                    "suggestion",
                    "1.0",
                    1,
                    "action_offer",
                    "2026-03-24T00:00:00Z",
                    "2026-03-24T00:00:00Z",
                ),
            )

    result = await repo.get_suggestion(user_id=USER_ID, suggestion_id=SUGGESTION_ID)

    assert result.error is None
    assert result.data is not None
    assert result.data["has_suggestion"] is True


@pytest.mark.asyncio
async def test_save_suggestion_does_not_overwrite_existing_terminal_row(
    tmp_path: Path,
) -> None:
    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)

    created = await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at="2026-03-24T00:00:00Z",
    )
    assert created.error is None

    finalized = await repo.finalize_suggestion_start_error_if_processing(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        error_code="START_FAILED",
        error_message="boom",
    )
    assert finalized.error is None
    assert finalized.data is not None
    assert finalized.data["status"] == "error"

    saved = await repo.save_suggestion(
        _success_response(answer="late-success"),
        prompt_name="suggestion",
        prompt_version="1.0",
        prompt_text="prompt",
        response_text="response",
    )

    assert saved.error is None
    assert saved.data is not None
    assert saved.data["status"] == "error"
    assert saved.data["answer"] is None
    assert saved.data["error"]["error_code"] == "START_FAILED"


@pytest.mark.asyncio
async def test_message_only_suggestion_rejects_generic_reaction_and_action_updates(
    tmp_path: Path,
) -> None:
    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)

    created = await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at="2026-03-24T00:00:00Z",
    )
    assert created.error is None

    saved = await repo.save_suggestion(
        _message_only_response(answer="message only"),
        prompt_name="suggestion",
        prompt_version="1.0",
        prompt_text="prompt",
        response_text="response",
    )
    assert saved.error is None

    reaction_result = await repo.mark_user_reaction(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        user_reaction="rejected",
        rejected_at="2026-03-24T00:00:01Z",
    )
    status_result = await repo.update_action_status(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        action_status="processing",
    )

    assert (
        reaction_result.error
        == "mark_user_reaction is not allowed for message_only suggestions"
    )
    assert (
        status_result.error
        == "update_action_status is not allowed for message_only suggestions"
    )

    current = await repo.get_suggestion(user_id=USER_ID, suggestion_id=SUGGESTION_ID)
    assert current.error is None
    assert current.data is not None
    assert current.data["interaction_contract"] == "message_only"
    assert current.data["user_reaction"] is None
    assert current.data["action_status"] is None


@pytest.mark.asyncio
async def test_action_terminal_projection_failure_rolls_back_suggestion_update(
    tmp_path: Path,
) -> None:
    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)
    await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at="2026-03-24T00:00:00Z",
    )
    await repo.save_suggestion(
        _success_response(answer="action offer"),
        prompt_name="suggestion",
        prompt_version="1.0",
        prompt_text="prompt",
        response_text="response",
    )
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO agent_actions(
                action_id, user_id, suggestion_id, initial_user_message_id,
                status, execution_target_json, final_output,
                prompt_name, prompt_version, created_at, updated_at
            ) VALUES ('action-1', ?, ?, 'message-1', 'queued',
                      '{"kind":"scratch"}', '', 'action/executing', '1.0', ?, ?)
            """,
            (USER_ID, SUGGESTION_ID, "2026-03-24T00:00:01Z", "2026-03-24T00:00:01Z"),
        )

    result = await repo.finalize_action_terminal_and_project_history(
        command=FinalizeActionTerminalCommand(
            process_completed_event_id="event-1",
            suggestion_id=SUGGESTION_ID,
            user_id=USER_ID,
            command_id="message-1",
            process_id="process-1",
            action_id="action-1",
            accepted_at="2026-03-24T00:00:01Z",
            completed_at="2026-03-24T00:01:00Z",
            action_status="error",
            failure_code="ACTION_FAILED",
            failure_stage="running_failed",
            failure_message_public="Action failed.",
        )
    )

    assert result.error == "Action is not processing"
    with sqlite3.connect(db_path) as connection:
        suggestion_state = connection.execute(
            """
            SELECT accepted_at, action_status
            FROM agent_suggestions
            WHERE suggestion_id = ?
            """,
            (SUGGESTION_ID,),
        ).fetchone()
        action_status = connection.execute(
            "SELECT status FROM agent_actions WHERE action_id = 'action-1'"
        ).fetchone()[0]
        event_count = connection.execute(
            "SELECT COUNT(*) FROM agent_process_events"
        ).fetchone()[0]

    assert suggestion_state == (None, None)
    assert action_status == "queued"
    assert event_count == 0
    persisted_state = await repo.get_suggestion_state(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
    )
    assert persisted_state.data is not None
    assert persisted_state.data["action_id"] == "action-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("action_offer", [False, True])
async def test_recent_suggestions_include_the_actual_user_reply_and_reaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action_offer: bool,
) -> None:
    from datetime import UTC, datetime

    from pantaray_agents.local_runtime.runtime.action_messages import (
        NewActionTarget,
        SubmitActionMessageCommand,
        submit_action_message,
    )
    from pantaray_agents.local_runtime.runtime.session_store import (
        import_desktop_session,
    )
    from pantaray_agents.schema.agent.action_message import (
        ActionUserMessageInput,
        SuggestionApprovalInput,
    )

    db_path = _bootstrap_db(tmp_path)
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", str(BUSY_TIMEOUT_MS))
    import_desktop_session(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id=USER_ID,
        desktop_access_token="header.payload.signature",
        expires_at="2099-01-01T00:00:00Z",
        session_version="1",
    )
    now = datetime.now(UTC).isoformat()
    repo = _repo(db_path)
    await repo.create_processing_suggestion_row(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, created_at=now
    )
    response = (_success_response if action_offer else _message_only_response)(
        answer="Review the estimate?"
    )
    saved = await repo.save_suggestion(
        response, prompt_name="suggestion", prompt_version="react_v2"
    )
    assert saved.error is None
    content = (
        response.answer
        if action_offer
        else "This is already complete; focus on the launch."
    )
    submit_action_message(
        SubmitActionMessageCommand(
            user_id=USER_ID,
            target=(
                NewActionTarget(suggestion_id=SUGGESTION_ID)
                if action_offer
                else NewActionTarget(reply_to_suggestion_id=SUGGESTION_ID)
            ),
            message=ActionUserMessageInput(
                message_id="reply-1",
                content=content,
                suggestion_approval=(
                    SuggestionApprovalInput(
                        suggestion_id=SUGGESTION_ID,
                        approved_at=now,
                        summary="summary",
                        organization_name="Wakakusa",
                        project_name="Pantaray",
                    )
                    if action_offer
                    else None
                ),
                supplement="Prepare a draft only." if action_offer else None,
            ),
        )
    )
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO users(user_id,ui_language,created_at,updated_at) VALUES ('other','ja',?,?)",
            (now, now),
        )
        connection.execute(
            """INSERT INTO agent_suggestions(suggestion_id,user_id,status,has_suggestion,answer,created_at,updated_at)
               VALUES ('other-suggestion','other','success',1,'Private other-user suggestion',?,?)""",
            (now, now),
        )
    recent = await repo.get_recent_suggestions(USER_ID, limit=5)
    assert recent.error is None
    assert recent.data is not None and len(recent.data) == 1
    entry = recent.data[0]
    assert entry["interaction_contract"] == (
        "action_offer" if action_offer else "message_only"
    )
    assert entry["user_reaction"] == ("accepted" if action_offer else None)
    # An approval's content repeats the Suggestion; only the supplement is the reply.
    assert entry["user_reply"] == ("Prepare a draft only." if action_offer else content)
    assert entry["action_status"] == "queued"
    assert entry["action_result"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("follow_up_process_status", "action_status"),
    [("canceled", "canceled"), ("running", "processing")],
)
async def test_recent_suggestions_keep_the_latest_successful_action_result(
    tmp_path: Path,
    follow_up_process_status: str,
    action_status: str,
) -> None:
    from pantaray_agents.schema.agent.action_message import (
        ActionUserMessageInput,
        SuggestionApprovalInput,
    )

    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)
    now = "2099-01-01T00:00:00Z"
    await repo.create_processing_suggestion_row(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, created_at=now
    )
    await repo.save_suggestion(
        _success_response(answer="Check whether PR #1467 is merged?"),
        prompt_name="suggestion",
        prompt_version="react_v2",
    )
    approval = ActionUserMessageInput(
        message_id="message-1",
        content="Check whether PR #1467 is merged?",
        suggestion_approval=SuggestionApprovalInput(
            suggestion_id=SUGGESTION_ID, approved_at=now
        ),
    ).model_dump_json()
    follow_up_terminal = (
        "'event-2'" if follow_up_process_status == "canceled" else "NULL"
    )
    with sqlite3.connect(db_path) as connection:
        # A follow-up turn clears agent_actions.final_output; the first turn's
        # successful terminal is the result the Suggestion must still see.
        connection.executescript(
            f"""
            INSERT INTO agent_actions(action_id,user_id,suggestion_id,initial_user_message_id,
              execution_target_json,status,final_output,prompt_name,prompt_version,created_at,updated_at)
            VALUES ('action-1','{USER_ID}','{SUGGESTION_ID}','message-1','{{"kind":"scratch"}}',
              '{action_status}','','action','1','{now}','{now}');
            INSERT INTO processes(process_id,user_id,kind,status,action_id,started_at,updated_at,
              completed_at,heartbeat_at,terminal_event_id,next_event_seq)
            VALUES ('run-1','{USER_ID}','action','completed','action-1','{now}','{now}','{now}','{now}','event-1',2),
              ('run-2','{USER_ID}','action','{follow_up_process_status}','action-1','{now}','{now}',
               NULL,'{now}',{follow_up_terminal},2);
            INSERT INTO process_events(process_id,event_seq,event_id,event_name,payload_json,created_at)
            VALUES ('run-1',1,'event-1','stream_end','{{"final_output":"PR #1467 is already merged."}}','{now}'),
              ('run-2',1,'event-2','stream_end','{{"final_output":null}}','{now}');
            INSERT INTO agent_action_steps(step_id,action_id,user_id,step_number,local_step_number,
              short_step_id,step_type,step_name,status,goal_handle,user_message_id,user_message_json,
              user_request_text,accepted_sequence,adopted_process_id,created_at)
            VALUES ('step-1','action-1','{USER_ID}',1,1,'S-1-USER','user_request','user_request',
              'success','S','message-1','{approval}','Check whether PR #1467 is merged?',1,'run-1','{now}'),
              ('step-2','action-1','{USER_ID}',2,2,'S-2-USER','user_request','user_request',
              'success','S',NULL,NULL,'Also check CI',2,'run-2','{now}');
            """
        )

    recent = await repo.get_recent_suggestions(USER_ID)

    assert recent.data is not None
    entry = recent.data[0]
    assert entry["user_reply"] is None
    assert entry["action_status"] == action_status
    assert entry["action_result"] == "PR #1467 is already merged."


@pytest.mark.asyncio
async def test_recent_suggestions_keep_dismissal_distinct_from_no_reply(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)
    await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at=datetime.now(UTC).isoformat(),
    )
    await repo.save_suggestion(
        _success_response(answer="Review again?"),
        prompt_name="suggestion",
        prompt_version="react_v2",
    )
    reaction = await repo.mark_user_reaction(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, user_reaction="dismiss"
    )
    assert reaction.error is None
    recent = await repo.get_recent_suggestions(USER_ID)
    assert recent.data is not None
    assert recent.data[0]["user_reaction"] == "rejected"
    assert recent.data[0]["dismiss_reason"] is None
    assert recent.data[0]["user_reply"] is None


@pytest.mark.asyncio
async def test_recent_suggestions_carry_the_lens_the_selector_recorded(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime, timedelta

    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)
    now = datetime.now(UTC)
    for offset, suggestion_id in enumerate(("sug-old", "sug-lens")):
        await repo.create_processing_suggestion_row(
            user_id=USER_ID,
            suggestion_id=suggestion_id,
            created_at=(now + timedelta(seconds=offset)).isoformat(),
        )
        saved = await repo.save_suggestion(
            _success_response(answer=suggestion_id).model_copy(
                update={"suggestion_id": suggestion_id}
            ),
            prompt_name="suggestion",
            prompt_version="react_v3",
        )
        assert saved.error is None
    # The selector's record, then the writer's step after it.
    for step_number, tool_output in (
        (30_001, {"selected_lens": "take_over"}),
        (30_002, None),
    ):
        step = await repo.save_suggestion_run_step(
            suggestion_id="sug-lens",
            step_number=step_number,
            step_kind="llm",
            status="success",
            tool_output=tool_output,
        )
        assert step.error is None

    recent = await repo.get_recent_suggestions(USER_ID)

    assert recent.data is not None
    assert [(row["answer"], row["lens"]) for row in recent.data] == [
        ("sug-lens", "take_over"),
        ("sug-old", None),
    ]


@pytest.mark.asyncio
async def test_dismissal_keeps_the_users_reason_for_the_next_suggestion_run(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)
    await repo.create_processing_suggestion_row(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        created_at=datetime.now(UTC).isoformat(),
    )
    await repo.save_suggestion(
        _success_response(answer="Review again?"),
        prompt_name="suggestion",
        prompt_version="react_v2",
    )
    reaction = await repo.mark_user_reaction(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        user_reaction="dismiss",
        dismiss_reason="The review is already done.",
    )
    assert reaction.error is None
    assert reaction.data is not None
    assert reaction.data["dismiss_reason"] == "The review is already done."
    recent = await repo.get_recent_suggestions(USER_ID)
    assert recent.data is not None
    assert recent.data[0]["dismiss_reason"] == "The review is already done."
    # The reason is recorded with the dismissal; nothing was started for it.
    assert recent.data[0]["action_status"] is None
    assert recent.data[0]["user_reply"] is None
    with sqlite3.connect(db_path) as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM agent_actions").fetchone()[0] == 0
        )


@pytest.mark.asyncio
async def test_recent_suggestions_carry_the_users_later_instructions_in_the_action(
    tmp_path: Path,
) -> None:
    from pantaray_agents.schema.agent.action_message import (
        ActionUserMessageInput,
        SuggestionApprovalInput,
    )

    db_path = _bootstrap_db(tmp_path)
    repo = _repo(db_path)
    now = "2099-01-01T00:00:00Z"
    await repo.create_processing_suggestion_row(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, created_at=now
    )
    await repo.save_suggestion(
        _success_response(answer="Investigate fast-uri and update it?"),
        prompt_name="suggestion",
        prompt_version="react_v2",
    )

    def message(message_id: str, content: str, *, approval: bool = False) -> str:
        return ActionUserMessageInput(
            message_id=message_id,
            content=content,
            suggestion_approval=SuggestionApprovalInput(
                suggestion_id=SUGGESTION_ID, approved_at=now
            )
            if approval
            else None,
        ).model_dump_json()

    rows = [
        (
            1,
            "m-1",
            message("m-1", "Investigate fast-uri and update it?", approval=True),
        ),
        (2, "m-2", message("m-2", "Investigate only, do not update")),
        # The same instruction sent twice is one instruction.
        (3, "m-3", message("m-3", "Investigate only, do not update")),
        (4, "m-4", message("m-4", "Keep going")),
    ]
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            f"""INSERT INTO agent_actions(action_id,user_id,suggestion_id,initial_user_message_id,
              execution_target_json,status,final_output,prompt_name,prompt_version,created_at,updated_at)
            VALUES ('action-1','{USER_ID}','{SUGGESTION_ID}','m-1','{{"kind":"scratch"}}',
              'processing','','action','1','{now}','{now}')"""
        )
        connection.execute(
            f"""INSERT INTO processes(process_id,user_id,kind,status,action_id,started_at,
              updated_at,heartbeat_at,next_event_seq)
            VALUES ('run-1','{USER_ID}','action','running','action-1','{now}','{now}','{now}',1)"""
        )
        for index, (step_number, message_id, payload) in enumerate(rows, start=1):
            connection.execute(
                """INSERT INTO agent_action_steps(step_id,action_id,user_id,step_number,
                  local_step_number,short_step_id,step_type,step_name,status,goal_handle,
                  user_message_id,user_message_json,user_request_text,accepted_sequence,
                  adopted_process_id,created_at)
                VALUES (?, 'action-1', ?, ?, ?, ?, 'user_request', 'user_request',
                  'success', 'S', ?, ?, 'text', ?, 'run-1', ?)""",
                (
                    f"step-{index}",
                    USER_ID,
                    step_number,
                    step_number,
                    f"S-{index}-USER",
                    message_id,
                    payload,
                    index,
                    now,
                ),
            )

    recent = await repo.get_recent_suggestions(USER_ID)

    assert recent.data is not None
    assert recent.data[0]["action_followups"] == [
        "Investigate only, do not update",
        "Keep going",
    ]


TOKYO = ZoneInfo("Asia/Tokyo")
# Wednesday in Tokyo; its week starts on Monday 2026-11-02.
NOW = TodoClock(now="2026-11-04T03:00:00.000Z", zone=TOKYO)


def _todo_rows(db_path: Path) -> list[dict[str, object]]:
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM todo_items WHERE user_id = ?", (USER_ID,)
            )
        ]


def _todo_revision(db_path: Path) -> int:
    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT revision FROM todo_revisions WHERE user_id = ?", (USER_ID,)
        ).fetchone()
    return 0 if row is None else int(row[0])


async def _save_with_todo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    response: SuggestionAgentResponse,
) -> tuple[Path, LocalSuggestionRepository]:
    """Save `response` as the job does, in a database with the project Pantaray."""

    db_path = _bootstrap_db(tmp_path)
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO workspace_projects(project_id, user_id, display_name, "
            "created_at, updated_at) VALUES ('project-p', ?, 'Pantaray', ?, ?)",
            (USER_ID, NOW.now, NOW.now),
        )
    monkeypatch.setattr(suggestion_repository_module, "read_todo_clock", lambda: NOW)
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", str(BUSY_TIMEOUT_MS))
    repo = _repo(db_path)
    await repo.create_processing_suggestion_row(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, created_at=NOW.now
    )
    saved = await repo.save_suggestion(
        response, prompt_name="suggestion", prompt_version="1.0"
    )
    assert saved.error is None
    return db_path, repo


def _offer(todo: SuggestionTodo) -> SuggestionAgentResponse:
    return _success_response(answer="Send the reply?").model_copy(update={"todo": todo})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("todo", "expected"),
    [
        (
            SuggestionTodo(
                text="Send the reply",
                outcome="open",
                note=None,
                due_on=date(2026, 12, 31),
                completion="work",
            ),
            HandedOver(),
        ),
        (
            SuggestionTodo(
                text="Send the reply",
                outcome="partial",
                note="Drafted.",
                due_on=date(2026, 12, 31),
                completion="work",
            ),
            Partial(note="Drafted."),
        ),
        # Continued work waits for the user's answer to the offer.
        (
            SuggestionTodo(
                text="Send the reply",
                outcome="continue",
                note="Not sent.",
                due_on=date(2026, 12, 31),
                completion="work",
            ),
            Waiting(reason="approval", note="Not sent."),
        ),
    ],
)
async def test_an_offer_is_saved_with_exactly_one_ai_todo_in_its_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    todo: SuggestionTodo,
    expected: object,
) -> None:
    db_path, repo = await _save_with_todo(tmp_path, monkeypatch, _offer(todo))

    # A retried save finds the row finished and writes nothing again.
    again = await repo.save_suggestion(
        _offer(todo), prompt_name="suggestion", prompt_version="1.0"
    )

    assert again.error is None
    [row] = _todo_rows(db_path)
    assert _todo_revision(db_path) == 1
    assert (
        row["todo_id"],
        row["text"],
        row["author"],
        row["origin_kind"],
        row["suggestion_id"],
        row["project_id"],
        row["starts_on"],
        row["due_date"],
    ) == (
        suggestion_todo_id(SUGGESTION_ID),
        "Send the reply",
        "ai",
        "suggestion",
        SUGGESTION_ID,
        "project-p",
        "2026-11-04",
        "2026-12-31",
    )
    entry = read_todo(user_id=USER_ID, todo_id=str(row["todo_id"]))
    assert entry is not None
    assert entry.conversation == SuggestionConversation(
        suggestion_id=SUGGESTION_ID, answered=False
    )
    assert display_state(entry.todo, entry.conversation, "2026-11-02") == expected


@pytest.mark.asyncio
async def test_an_offers_follow_ups_are_saved_as_its_todos_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Catches follow-ups lost on save, saved without the TODO that switches
    # them off and deletes them, or saved again by a retried save.
    followups = tuple(
        SuggestionFollowup(
            trigger_json=trigger,
            until=None,
            message=message,
            first_run=None,
        )
        for trigger, message in (
            ('{"at": "2999-01-07T00:00:00Z"}', "Draft the agenda."),
            ('{"every": "day", "offset": "510m"}', "Check for the venue's reply."),
        )
    )
    todo = SuggestionTodo(
        text="Send the reply",
        outcome="continue",
        note="Not sent.",
        due_on=date(2026, 12, 31),
        completion="work",
        followups=followups,
    )
    db_path, repo = await _save_with_todo(tmp_path, monkeypatch, _offer(todo))
    await repo.save_suggestion(
        _offer(todo), prompt_name="suggestion", prompt_version="1.0"
    )

    with sqlite3.connect(db_path) as connection:
        rows = connection.execute(
            """SELECT origin_todo_id, origin_action_id, trigger_json, message,
                 enabled, next_fire_at IS NOT NULL
               FROM user_hooks ORDER BY message"""
        ).fetchall()
    todo_id = suggestion_todo_id(SUGGESTION_ID)
    assert rows == [
        (todo_id, None, followups[1].trigger_json, followups[1].message, 1, 1),
        (todo_id, None, followups[0].trigger_json, followups[0].message, 1, 1),
    ]


@pytest.mark.asyncio
async def test_a_message_only_suggestion_is_an_unchecked_ai_todo_without_a_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path, _ = await _save_with_todo(
        tmp_path, monkeypatch, _message_only_response(answer="FYI")
    )

    [row] = _todo_rows(db_path)
    # Only the user checks it off, after looking at the work.
    assert (
        row["author"],
        row["checked_by"],
        row["checked_at"],
        row["report_kind"],
    ) == ("ai", None, None, None)
    # No target project was named, so the TODO has none.
    assert row["project_id"] is None


@pytest.mark.asyncio
async def test_a_todo_that_opening_completes_is_checked_only_the_first_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    todo = SuggestionTodo(
        text="Check the new rate",
        outcome="open",
        note=None,
        due_on=date(2026, 12, 31),
        completion="opening",
    )
    response = _message_only_response(answer="FYI").model_copy(update={"todo": todo})
    await _save_with_todo(tmp_path, monkeypatch, response)
    todo_id = suggestion_todo_id(SUGGESTION_ID)
    register_logged_out_owner(USER_ID)
    request.addfinalizer(reset_logged_out_owner)

    open_suggestion_todo(user_id=USER_ID, suggestion_id=SUGGESTION_ID, clock=NOW)

    entry = read_todo(user_id=USER_ID, todo_id=todo_id)
    assert entry is not None
    assert entry.todo.origin == SuggestionOrigin(SUGGESTION_ID, "opened")
    assert entry.todo.check == TodoCheck(by="user", at=NOW.now)
    # Once the user unchecks it, opening it again leaves it unchecked.
    set_todo_check(
        user_id=USER_ID, todo_id=todo_id, by="user", checked=False, clock=NOW
    )
    open_suggestion_todo(user_id=USER_ID, suggestion_id=SUGGESTION_ID, clock=NOW)
    entry = read_todo(user_id=USER_ID, todo_id=todo_id)
    assert entry is not None and entry.todo.check is None


@pytest.mark.asyncio
async def test_a_notice_asking_the_user_waits_on_their_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    todo = SuggestionTodo(
        text="Reply to A",
        outcome="needs_user",
        note="Is Friday ok?",
        due_on=date(2026, 12, 31),
        completion="work",
    )
    response = _message_only_response(answer="Is Friday ok?").model_copy(
        update={"todo": todo}
    )
    await _save_with_todo(tmp_path, monkeypatch, response)

    entry = read_todo(user_id=USER_ID, todo_id=suggestion_todo_id(SUGGESTION_ID))
    assert entry is not None
    assert display_state(entry.todo, entry.conversation, "2026-11-02") == Waiting(
        reason="reply", note="Is Friday ok?"
    )


@pytest.mark.asyncio
async def test_a_project_name_that_is_not_exactly_a_project_leaves_the_todo_without_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _offer(
        SuggestionTodo(
            text="Send the reply",
            outcome="open",
            note=None,
            due_on=date(2026, 12, 31),
            completion="work",
        )
    ).model_copy(
        update={
            "target_context": SuggestionTargetContext(
                organization_name=None, project_name="pantaray"
            )
        }
    )

    db_path, _ = await _save_with_todo(tmp_path, monkeypatch, response)

    [row] = _todo_rows(db_path)
    assert row["project_id"] is None


@pytest.mark.asyncio
async def test_a_todo_the_list_cannot_hold_fails_the_whole_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _bootstrap_db(tmp_path)
    monkeypatch.setattr(suggestion_repository_module, "read_todo_clock", lambda: NOW)
    repo = _repo(db_path)
    await repo.create_processing_suggestion_row(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, created_at=NOW.now
    )

    saved = await repo.save_suggestion(
        _offer(
            SuggestionTodo(
                text="Send\nthe reply",
                outcome="open",
                note=None,
                due_on=date(2026, 12, 31),
                completion="work",
            )
        ),
        prompt_name="suggestion",
        prompt_version="1.0",
        on_committed=lambda: pytest.fail("nothing was committed"),
    )

    assert saved.error == "the Suggestion's TODO is invalid_text"
    assert _todo_rows(db_path) == []
    row = await repo.get_suggestion(user_id=USER_ID, suggestion_id=SUGGESTION_ID)
    assert row.data is not None
    assert (row.data["status"], row.data["answer"]) == ("processing", None)


@pytest.mark.asyncio
async def test_off_a_shown_suggestion_is_saved_without_a_todo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(todo_ux_feature, "TODO_UX_ENABLED", False)
    response = _success_response(answer="Send the reply?").model_copy(
        update={"todo": None}
    )

    db_path, repo = await _save_with_todo(tmp_path, monkeypatch, response)

    assert _todo_rows(db_path) == []
    assert _todo_revision(db_path) == 0
    row = await repo.get_suggestion(user_id=USER_ID, suggestion_id=SUGGESTION_ID)
    assert row.data is not None
    assert (row.data["status"], row.data["answer"]) == ("success", "Send the reply?")


@pytest.mark.asyncio
async def test_on_a_shown_suggestion_without_its_todo_is_not_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _bootstrap_db(tmp_path)
    monkeypatch.setattr(suggestion_repository_module, "read_todo_clock", lambda: NOW)
    repo = _repo(db_path)
    await repo.create_processing_suggestion_row(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, created_at=NOW.now
    )

    saved = await repo.save_suggestion(
        _success_response(answer="Send the reply?").model_copy(update={"todo": None}),
        prompt_name="suggestion",
        prompt_version="1.0",
    )

    assert saved.error == "a shown Suggestion needs its TODO"
    assert _todo_rows(db_path) == []


@pytest.mark.asyncio
async def test_a_runs_goals_are_saved_and_delivered_all_or_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pantaray_agents.orchestration.ws.suggestion_relay import (
        read_relayable_suggestion_processes,
    )
    from pantaray_agents.repositories.runtime_ports import OtherGoalSuggestion

    db_path = _bootstrap_db(tmp_path)
    monkeypatch.setattr(suggestion_repository_module, "read_todo_clock", lambda: NOW)
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", str(BUSY_TIMEOUT_MS))
    repo = _repo(db_path)
    await repo.create_processing_suggestion_row(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, created_at=NOW.now
    )
    own = _message_only_response(answer="First goal")
    others = [
        OtherGoalSuggestion(
            suggestion=_message_only_response(answer=answer).model_copy(
                update={"suggestion_id": suggestion_id}
            ),
            response_text=answer,
            process_id=f"process-{suggestion_id}",
            lens="take_over",
        )
        for suggestion_id, answer in (("sug-2", "Second goal"), ("sug-3", "Third"))
    ]

    async def save() -> None:
        saved = await repo.save_suggestion(
            own, prompt_name="suggestion", prompt_version="1.0", others=others
        )
        assert saved.error is None

    def delivered() -> list[tuple[str, str]]:
        return read_relayable_suggestion_processes(
            db_path=db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            user_id=USER_ID,
            since="2000-01-01T00:00:00.000Z",
        )

    # The last goal's delivery fails, as a crash or lock partway would: nothing
    # of the run is kept, so the retry still finds its own row open.
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO processes(process_id, user_id, kind, status, started_at, "
            "updated_at, heartbeat_at, next_event_seq) VALUES "
            "('process-sug-3', ?, 'insight', 'success', ?, ?, ?, 1)",
            (USER_ID, NOW.now, NOW.now, NOW.now),
        )
    with pytest.raises(sqlite3.IntegrityError):
        await save()
    assert _todo_rows(db_path) == []
    assert delivered() == []
    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM processes WHERE process_id = 'process-sug-3'")

    await save()
    # A save replayed after the run finished writes none of it again.
    await save()

    assert sorted(str(row["suggestion_id"]) for row in _todo_rows(db_path)) == [
        SUGGESTION_ID,
        "sug-2",
        "sug-3",
    ]
    assert sorted(delivered()) == [
        ("process-sug-2", "sug-2"),
        ("process-sug-3", "sug-3"),
    ]
    # Later runs see which angle found each.
    recent = await repo.get_recent_suggestions(USER_ID)
    assert recent.data is not None
    assert sorted(
        (row["answer"], row["lens"])
        for row in recent.data
        if row["answer"] != "First goal"
    ) == [("Second goal", "take_over"), ("Third", "take_over")]

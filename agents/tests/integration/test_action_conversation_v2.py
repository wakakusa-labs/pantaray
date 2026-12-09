from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pantaray_agents.action_status import build_finalize_action_terminal_command
from pantaray_agents.agents.action_agent.runtime.checkpoint import (
    RUNTIME_STATE_CHECKPOINT_VERSION,
    build_runtime_state_checkpoint,
)
from pantaray_agents.agents.action_agent.runtime.handlers.nodes.assistant_message import (
    project_persisted_assistant_messages,
)
from pantaray_agents.agents.action_agent.runtime.handlers.nodes.user_request import (
    project_persisted_user_request_step,
)
from pantaray_agents.agents.action_agent.runtime.state import (
    ActionAgentState,
    create_initial_state,
)
from pantaray_agents.app.shared import install_common_exception_handlers
from pantaray_agents.application.action.resume_service import (
    ActionResumeService,
    ResumeDeps,
)
from pantaray_agents.auth_http import get_current_user_id_from_token
from pantaray_agents.local_runtime.agent_state import LocalActionRepository
from pantaray_agents.local_runtime.hooks.events import ActionTurnEnded
from pantaray_agents.local_runtime.memory_catalog.checkpoint import (
    serialize_memory_draft,
)
from pantaray_agents.local_runtime.memory_catalog.draft import create_memory_draft
from pantaray_agents.local_runtime.memory_catalog.models import MemoryDocument
from pantaray_agents.local_runtime.memory_catalog.repository import (
    ensure_preparing_node,
)
from pantaray_agents.local_runtime.runtime import action_messages as submission
from pantaray_agents.local_runtime.runtime.action_approval_review import (
    action_request_rows,
    action_request_words,
)
from pantaray_agents.local_runtime.runtime.action_job_runtime_repository import (
    ActionJobPreparation,
    ActionJobRuntimeRepository,
)
from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_RESUME_REQUEST_TEXT,
    ACTION_TODO_PICKUP_REQUEST_TEXT,
    ActionHookTurn,
    NewActionTarget,
    SubmitActionMessageCommand,
)
from pantaray_agents.local_runtime.runtime.action_message_process_fence import (
    resolve_action_process_lineage_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_messages import (
    submit_action_message,
)
from pantaray_agents.local_runtime.runtime.action_stopped_run_note import (
    ACTION_STOPPED_RUN_NOTE,
    ACTION_STOPPED_SUBAGENTS_NOTE,
)
from pantaray_agents.local_runtime.runtime.action_subagent_queue import (
    enqueue_action_subagent_job_in_connection,
)
from pantaray_agents.local_runtime.runtime.action_terminal_repository import (
    ActionTerminalRepository,
)
from pantaray_agents.local_runtime.runtime.job_payload_builder import (
    build_action_subagent_job_payload,
)
from pantaray_agents.local_runtime.runtime.job_queue_runtime import (
    claim_next_pending_action_job,
)
from pantaray_agents.local_runtime.runtime.process_events import (
    append_local_action_step_event,
)
from pantaray_agents.local_runtime.runtime.session_store import (
    import_desktop_session,
    mark_configured,
    reset_desktop_session_store,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.runtime.welcome_suggestion import (
    welcome_suggestion_id,
)
from pantaray_agents.local_runtime.storage.migrations import (
    apply_migrations,
    load_default_migrations,
)
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.suggestion_state.public_process_events import (
    append_public_process_event,
)
from pantaray_agents.local_runtime.tooling.agent_experience.action_history import (
    ActionTurnWindow,
    AgentExperienceActionHistoryTools,
)
from pantaray_agents.routers import action_messages as message_router
from pantaray_agents.routers.local.registry import register_local_routers
from pantaray_agents.schema.action_conversation import (
    ActionAssistantMessageEventData,
    ActionConversationPage,
    UserEntry,
)
from pantaray_agents.schema.agent.action import (
    ActionAgentRequest,
    ActionUserMessageInput,
    RuntimeStateCheckpointPayload,
    StepType,
    SuggestionApprovalInput,
)
from pantaray_agents.schema.agent.action_assistant_message import (
    ActionAssistantMessageStep,
    ActionLlmTurnCommit,
)
from pantaray_agents.schema.agent.base import AgentError, StepStatusType
from pantaray_agents.schema.repositories.repository import RepositoryResult
from pantaray_agents.tasks.action_user_message import parse_action_user_message
from pantaray_agents.tasks.types import ActionJobRuntimePayload
from pantaray_agents.tools.contract import ReactToolCall, ToolCallEnvelope
from pantaray_llm.profiles.subagent_models import SUBAGENT_MODEL_SETTINGS

BUSY_TIMEOUT_MS = 1_000
USER_ID = "user-1"
PRIVATE_THINKING = "private-thinking-marker"
PRIVATE_TOOL_INPUT = "private-tool-input-marker"
VISIBLE_TOOL_SUBJECT = "src/app.py"
MESSAGES_PATH = f"/v1/agents/users/{USER_ID}/actions/messages"


@pytest.fixture
def runtime_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, Path]]:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=load_default_migrations(),
    )
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", str(BUSY_TIMEOUT_MS))
    _import_session(db_path)

    app = FastAPI()
    register_local_routers(app)
    install_common_exception_handlers(app)
    app.dependency_overrides[get_current_user_id_from_token] = lambda: USER_ID
    with TestClient(app) as client:
        yield client, db_path


def _import_session(db_path: Path) -> None:
    import_desktop_session(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id=USER_ID,
        desktop_access_token="header.payload.signature",
        expires_at="2099-01-01T00:00:00Z",
        session_version="1",
    )
    # The worker only claims once Electron main has applied `configure`.
    mark_configured()


def _message(
    message_id: str,
    content: str,
    *,
    action_id: str | None = None,
    expected_process_id: str | None = None,
) -> dict[str, object]:
    return {
        "target": (
            {"kind": "new"}
            if action_id is None
            else {
                "kind": "existing",
                "action_id": action_id,
                "expected_process_id": expected_process_id,
            }
        ),
        "message": {
            "version": 1,
            "message_id": message_id,
            "content": content,
            "images": [],
            "language": "ja",
        },
    }


def test_message_waits_for_a_competing_writer_and_replays_without_duplication(
    runtime_client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_path = runtime_client
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1")
    began_write = Event()

    def trace_begin(sql: str) -> None:
        if sql == "BEGIN IMMEDIATE":
            began_write.set()

    def watch_connection(connection: sqlite3.Connection, busy_timeout_ms: int) -> None:
        configure_connection(connection, busy_timeout_ms)
        connection.set_trace_callback(trace_begin)

    monkeypatch.setattr(submission, "configure_connection", watch_connection)
    request = _message("contended", "Continue after storage becomes available")
    with (
        closing(sqlite3.connect(db_path)) as writer,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        writer.execute("BEGIN IMMEDIATE")
        sending = executor.submit(client.post, MESSAGES_PATH, json=request)
        try:
            assert began_write.wait(timeout=5)
            # Keep the writer locked beyond the configured background timeout.
            with pytest.raises(TimeoutError):
                sending.result(timeout=0.25)
        finally:
            writer.rollback()
        response = sending.result(timeout=5)

    assert response.status_code == 200, response.text
    replay = client.post(MESSAGES_PATH, json=request)
    assert replay.status_code == 200, replay.text
    assert replay.json() == response.json()
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM agent_action_steps WHERE user_message_id = ?",
            ("contended",),
        ).fetchone() == (1,)
        assert connection.execute("SELECT COUNT(*) FROM jobs").fetchone() == (1,)


def test_message_reports_the_database_still_busy_without_saving_the_turn(
    runtime_client: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, db_path = runtime_client
    monkeypatch.setattr(
        message_router,
        "submit_canonical_action_message",
        partial(submit_action_message, write_lock_timeout_ms=1),
    )
    with closing(sqlite3.connect(db_path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        response = client.post(MESSAGES_PATH, json=_message("busy", "Wait"))
        writer.rollback()

    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["error_code"] == "ACTION_MESSAGE_STORAGE_BUSY"
    assert detail["error_message"] == "Local storage is busy. Try again."
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM agent_action_steps WHERE user_message_id = ?",
            ("busy",),
        ).fetchone() == (0,)


def _claim_and_prepare(
    db_path: Path, *, claimed_by: str
) -> tuple[ActionJobRuntimePayload, ActionJobPreparation]:
    payload = claim_next_pending_action_job(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        owner_user_id=USER_ID,
        claimed_by=claimed_by,
    )
    assert payload is not None
    preparation = ActionJobRuntimeRepository(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
    ).prepare_execution(
        payload=payload,
        started_at=now_utc_iso(),
    )
    assert preparation.skip_outcome is None
    return payload, preparation


def _read_state(
    client: TestClient, action_id: str, cursor: str | None = None
) -> dict[str, object]:
    params: dict[str, object] = {"limit": 100}
    if cursor is not None:
        params["cursor"] = cursor
    response = client.get(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/state", params=params
    )
    assert response.status_code == 200
    return response.json()


def _insert_reply_source(db_path: Path) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute(
            """INSERT INTO agent_suggestions(
                suggestion_id,user_id,status,has_suggestion,interaction_contract,
                answer,created_at,updated_at)
            VALUES ('comment-1',?,'success',1,'message_only','**先ほどの発言**',?,?)""",
            (USER_ID, now_utc_iso(), now_utc_iso()),
        )

        for name, data in (
            ("suggestion_chunk", {"content": "**先ほどの発言**"}),
            (
                "process_completed",
                {
                    "kind": "suggestion",
                    "status": "success",
                    "interaction_contract": "message_only",
                },
            ),
        ):
            append_public_process_event(
                connection=connection,
                event_id=f"comment-{name}",
                suggestion_id="comment-1",
                user_id=USER_ID,
                action_id=None,
                event_name=name,
                payload={"data": data, "meta": {"suggestion_id": "comment-1"}},
                created_at=now_utc_iso(),
            )


def test_assistant_message_is_public_history_before_the_first_user(
    runtime_client: tuple[TestClient, Path],
) -> None:
    client, db_path = runtime_client
    _insert_reply_source(db_path)
    request = _message("reply", "その件を詳しく")
    request["target"] = {"kind": "new", "reply_to_suggestion_id": "comment-1"}
    response = client.post(MESSAGES_PATH, json=request)
    assert response.status_code == 200, response.text
    started = response.json()
    _, preparation = _claim_and_prepare(db_path, claimed_by="worker:reply")
    assert [
        message.content for message in preparation.context.preceding_assistant_messages
    ] == ["**先ほどの発言**"]
    state = _read_state(client, started["action_id"])
    page = ActionConversationPage.model_validate_json(json.dumps(state))
    assert page.action.suggestion_id is None
    assert page.next_cursor is None
    assert [
        (entry.step_kind, entry.step_number, entry.content)
        for entry in page.runs[0].entries
    ] == [
        ("user", 2, "その件を詳しく"),
        ("assistant", 1, "**先ほどの発言**"),
    ]
    assert client.post(MESSAGES_PATH, json=request).json() == {
        **started,
        "action_status": "processing",
    }
    bootstrap = client.get("/api/agent/history/comment-1/overlay-bootstrap")
    assert bootstrap.status_code == 200, bootstrap.text
    assert bootstrap.json()["snapshot"]["actionId"] == started["action_id"]
    assert bootstrap.json()["snapshot"]["reactionState"] is None
    history = client.get("/api/agent/history", params={"limit": 25, "status": "all"})
    assert [(item["kind"], item["action_id"]) for item in history.json()["items"]] == [
        ("conversation", started["action_id"])
    ]
    search = client.get(
        "/api/agent/history", params={"search_text": "先ほどの発言", "status": "all"}
    )
    assert search.status_code == 200, search.text
    assert [item["action_id"] for item in search.json()["items"]] == [
        started["action_id"]
    ]
    assert (
        client.get(
            "/api/agent/history", params={"search_text": "unmatched", "status": "all"}
        ).json()["items"]
        == []
    )
    duplicate = _message("another-reply", "別の返信")
    duplicate["target"] = request["target"]
    assert client.post(MESSAGES_PATH, json=duplicate).status_code == 409


def test_a_todo_pickup_shows_the_ai_text_and_never_its_request_as_the_users(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """Pantaray starts the AI's own TODO: the user said nothing, so nothing shows
    or finds the USER row that opens the run, while the model reads both."""

    client, db_path = runtime_client
    todo_text = "週次の売上レポートの下書きを仕上げる"
    started = submit_action_message(
        SubmitActionMessageCommand(
            user_id=USER_ID,
            origin="todo_pickup",
            target=NewActionTarget(todo_text=todo_text),
            message=ActionUserMessageInput(
                message_id="todo-pickup", content=ACTION_TODO_PICKUP_REQUEST_TEXT
            ),
        )
    )
    action_id = started.action_id
    _, preparation = _claim_and_prepare(db_path, claimed_by="worker:todo")
    assert [
        message.content for message in preparation.context.preceding_assistant_messages
    ] == [todo_text]
    assert preparation.context.user_message.content == ACTION_TODO_PICKUP_REQUEST_TEXT

    state = client.get(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/state", params={"limit": 100}
    )
    assert state.status_code == 200, state.text
    assert ACTION_TODO_PICKUP_REQUEST_TEXT not in state.text
    page = ActionConversationPage.model_validate_json(state.text)
    assert "feedback_source_step_id" not in state.json()["runs"][0]["entries"][0]
    assert [
        [(entry.step_kind, entry.content) for entry in run.entries] for run in page.runs
    ] == [[("assistant", todo_text)]]
    assert page.unadopted_messages == ()

    history = client.get("/api/agent/history", params={"limit": 25, "status": "all"})
    assert history.status_code == 200, history.text
    assert [(item["action_id"], item["title"]) for item in history.json()["items"]] == [
        (action_id, todo_text)
    ]
    for search_text, found in (("売上レポート", [action_id]), ("Pantaray started", [])):
        search = client.get(
            "/api/agent/history", params={"search_text": search_text, "status": "all"}
        )
        assert search.status_code == 200, search.text
        assert [item["action_id"] for item in search.json()["items"]] == found

    reply = client.post(
        MESSAGES_PATH,
        json=_message(
            "todo-followup",
            f"> {todo_text}\n\nUse the latest figures.",
            action_id=action_id,
            expected_process_id=started.process_id,
        ),
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["disposition"] == "pending"


def test_a_reply_to_the_welcome_continues_it_as_an_ordinary_conversation(
    runtime_client: tuple[TestClient, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pantaray_agents.routers import suggestion as suggestion_router

    client, db_path = runtime_client
    welcome_path = f"/v1/agents/users/{USER_ID}/suggestions/welcome"
    welcome = "まずはあなたの仕事を理解するところから始めます。"
    # Until the desktop app's session is open, nothing could show the welcome.
    refused = client.post(welcome_path, json={"answer": welcome})
    assert refused.status_code == 503, refused.text
    assert client.get("/api/agent/history", params={"limit": 25}).json()["items"] == []
    monkeypatch.setattr(
        suggestion_router, "owner_has_deliverable_session", lambda _: True
    )
    created = client.post(welcome_path, json={"answer": welcome})
    assert created.status_code == 200, created.text
    assert created.json() == {"created": True}
    # The welcome is data of its own, so a repeat greets no one.
    assert client.post(welcome_path, json={"answer": "again"}).json() == {
        "created": False
    }
    # An unanswered welcome is listed in history instead of breaking it.
    history = client.get("/api/agent/history", params={"limit": 25, "status": "all"})
    assert history.status_code == 200, history.text
    assert [
        (item["kind"], item.get("suggestion_id")) for item in history.json()["items"]
    ] == [("suggestion", welcome_suggestion_id(USER_ID))]

    request = _message("welcome-reply", "今開いている資料を要約して")
    request["target"] = {
        "kind": "new",
        "reply_to_suggestion_id": welcome_suggestion_id(USER_ID),
    }
    response = client.post(MESSAGES_PATH, json=request)
    assert response.status_code == 200, response.text
    _, preparation = _claim_and_prepare(db_path, claimed_by="worker:welcome")
    assert [
        message.content for message in preparation.context.preceding_assistant_messages
    ] == [welcome]


def test_project_refs_are_stored_projected_and_given_to_the_model(
    runtime_client: tuple[TestClient, Path],
) -> None:
    client, db_path = runtime_client
    request = _message("message-refs", "\N{ROCKET} Check Demo App")
    message = request["message"]
    assert isinstance(message, dict)
    message["project_refs"] = [
        {
            "project_id": "project-1",
            "display_name": "Demo App",
            "paths": ["/workspace/demo-app"],
            "start": 8,
            "end": 16,
        }
    ]
    response = client.post(MESSAGES_PATH, json=request)
    assert response.status_code == 200, response.text

    state = _read_state(client, response.json()["action_id"])
    page = ActionConversationPage.model_validate_json(json.dumps(state))
    user = page.runs[0].entries[0]
    assert isinstance(user, UserEntry)
    assert [(ref.display_name, ref.start, ref.end) for ref in user.project_refs] == [
        ("Demo App", 8, 16)
    ]
    with sqlite3.connect(db_path) as connection:
        (request_text,) = connection.execute(
            "SELECT user_request_text FROM agent_action_steps WHERE user_message_id = ?",
            ("message-refs",),
        ).fetchone()
    assert request_text == (
        "\N{ROCKET} Check Demo App\n\n"
        "Referenced workspace projects:\n"
        "- Demo App: /workspace/demo-app"
    )


@pytest.mark.parametrize(
    "forgery",
    [
        {
            "kind": "new",
            "reply_to_suggestion_id": "comment-1",
            "assistant_message": "forged",
        },
        {
            "kind": "existing",
            "action_id": "unused",
            "reply_to_suggestion_id": "comment-1",
        },
    ],
)
def test_public_message_target_rejects_forged_assistant_content_and_followup_origin(
    runtime_client: tuple[TestClient, Path],
    forgery: dict[str, str],
) -> None:
    client, _ = runtime_client
    request = _message("forgery", "reply")
    request["target"] = forgery
    assert client.post(MESSAGES_PATH, json=request).status_code == 422


def _memory_draft_json(db_path: Path, action_id: str, final_output: str) -> str:
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        with connection:
            node = ensure_preparing_node(
                connection=connection,
                user_id=USER_ID,
                source="action",
                source_record_id=action_id,
            )
    draft = create_memory_draft(
        user_id=USER_ID,
        owner_node_id=node.node_id,
        base_revision_id=node.current_revision_id,
        documents=(MemoryDocument("body.md", final_output),),
    )
    return serialize_memory_draft(draft).model_dump_json()


def _insert_private_tool_state(
    db_path: Path, action_id: str, checkpoint: RuntimeStateCheckpointPayload
) -> None:
    with sqlite3.connect(db_path) as connection:
        with connection:
            connection.executemany(
                """
                INSERT INTO agent_action_steps(
                    step_id, action_id, user_id, step_number, step_type,
                    step_name, status, thinking, tool_args,
                    runtime_state_checkpoint, runtime_state_checkpoint_version,
                    created_at
                ) VALUES (?, ?, ?, ?, 'tool_execution', ?, 'success', ?, ?, ?, ?, ?)
                """,
                (
                    (
                        "visible-tool-step",
                        action_id,
                        USER_ID,
                        int(checkpoint["step"]),
                        "tool::read",
                        None,
                        json.dumps(
                            {
                                "tool_id": "read",
                                "args": {
                                    "path": VISIBLE_TOOL_SUBJECT,
                                    "step_note": PRIVATE_TOOL_INPUT,
                                },
                            }
                        ),
                        None,
                        None,
                        now_utc_iso(),
                    ),
                    (
                        "private-thinking-step",
                        action_id,
                        USER_ID,
                        int(checkpoint["step"]) + 1,
                        "tool::thinking",
                        PRIVATE_THINKING,
                        None,
                        json.dumps(checkpoint),
                        4,
                        now_utc_iso(),
                    ),
                ),
            )


def _terminal_checkpoint(
    preparation: ActionJobPreparation,
    action_id: str,
    completed_at: str,
    output: str,
    preceding: tuple[ActionJobPreparation, ...] = (),
) -> RuntimeStateCheckpointPayload:
    context = preparation.context
    projected = create_initial_state(
        user_id=USER_ID,
        suggestion_id=context.suggestion_id,
        action_id=action_id,
        started_at=context.accepted_at,
        max_steps=20,
        max_tool_steps=10,
        token_budget=None,
    )
    projected["phase"] = "executing"
    for turn in (*preceding, preparation):
        earlier = turn.context
        project_persisted_assistant_messages(
            projected,
            earlier.preceding_assistant_messages,
            before_step_number=earlier.user_step_number,
        )
        projected = project_persisted_user_request_step(
            projected,
            step_id=earlier.user_step_id,
            step_number=earlier.user_step_number,
            local_step_number=earlier.user_step_local_step_number,
            short_step_id=earlier.user_step_short_id,
            request_text=earlier.user_message.content,
            occurred_at=earlier.accepted_at,
            history_phase="executing",
        )
    projected["status"] = "success"
    projected["updated_at"] = completed_at
    projected["final_output"] = output
    return build_runtime_state_checkpoint(projected)


async def _commit_feedback_source(
    db_path: Path,
    payload: ActionJobRuntimePayload,
    preparation: ActionJobPreparation,
) -> ActionAssistantMessageEventData:
    action_id = payload["action_id"]
    context = preparation.context
    step_number = context.user_step_number + 1
    local_step_number = context.user_step_local_step_number + 1
    completed_at = now_utc_iso()
    step = ActionAssistantMessageStep(
        step_id="draft-commentary",
        step_number=step_number,
        local_step_number=local_step_number,
        short_step_id=f"S-{local_step_number}-ASSISTANT",
        content="The report currently uses a red cover.",
        created_at=completed_at,
    )
    result = await LocalActionRepository(
        db_path=db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
    ).save_action_step(
        step_id="draft-think",
        user_id=USER_ID,
        action_id=action_id,
        step_number=step_number + 1,
        local_step_number=local_step_number + 1,
        short_step_id=f"S-{local_step_number + 1}-THINK",
        step_type=StepType.LLM_OUTPUT,
        step_name="supervisor_think",
        status=StepStatusType.SUCCESS,
        goal_handle="S",
        parent_step_id=context.user_step_id,
        llm_response_text="Continue the report.",
        runtime_state_checkpoint={"step": step_number + 2},
        runtime_state_checkpoint_version=RUNTIME_STATE_CHECKPOINT_VERSION,
        started_at=completed_at,
        completed_at=completed_at,
        llm_turn=ActionLlmTurnCommit(
            user_step_id=context.user_step_id, messages=(step,)
        ),
    )
    assert result.error is None
    return ActionAssistantMessageEventData(
        action_id=action_id,
        process_id=payload["process_id"],
        step_kind="assistant",
        step_id=step.step_id,
        step_number=step_number,
        status="success",
    )


@pytest.mark.parametrize(
    "state_at_send", ["running", "just_completed", "different_run"]
)
async def test_submit_keeps_the_exact_commentary_reference(
    runtime_client: tuple[TestClient, Path], state_at_send: str
) -> None:
    client, db_path = runtime_client
    first = client.post(
        MESSAGES_PATH, json=_message("initial", "Write a report.")
    ).json()
    payload, preparation = _claim_and_prepare(db_path, claimed_by="worker:source")
    source = await _commit_feedback_source(db_path, payload, preparation)
    assert append_local_action_step_event(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        process_id=source.process_id,
        payload=source.model_dump(mode="json"),
    )
    active_process_id = source.process_id
    if state_at_send != "running":
        output, completed_at = "The report is complete.", now_utc_iso()
        await ActionTerminalRepository(
            db_path=db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
        ).finalize_action_job_terminal(
            command=build_finalize_action_terminal_command(
                process_completed_event_id="completed-report",
                suggestion_id=None,
                user_id=USER_ID,
                command_id=preparation.context.command_id,
                process_id=source.process_id,
                action_id=source.action_id,
                accepted_at=preparation.context.accepted_at,
                completed_at=completed_at,
                action_status="success",
                final_output=output,
                memory_draft_json=_memory_draft_json(db_path, source.action_id, output),
            ),
            job_id=payload["job_id"],
            runtime_state_checkpoint=_terminal_checkpoint(
                preparation, source.action_id, completed_at, output
            ),
        )
        if state_at_send == "different_run":
            following = client.post(
                MESSAGES_PATH,
                json=_message(
                    "unquoted", "Prepare the review.", action_id=source.action_id
                ),
            )
            assert following.status_code == 200, following.text
            _claim_and_prepare(db_path, claimed_by="worker:review")
            active_process_id = following.json()["process_id"]
            assert active_process_id != source.process_id

    correction = _message(
        "fix-cover",
        "Use a green cover.",
        action_id=first["action_id"],
        expected_process_id=active_process_id,
    )
    message = correction["message"]
    assert isinstance(message, dict)
    message["feedback_source_step_id"] = source.step_id
    accepted = client.post(MESSAGES_PATH, json=correction)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["disposition"] == (
        "started" if state_at_send == "just_completed" else "pending"
    )
    with closing(sqlite3.connect(db_path)) as connection:
        stored = connection.execute(
            """
            SELECT feedback.user_message_json, feedback.user_request_text,
                   feedback.expected_process_id, source.adopted_process_id
            FROM agent_action_steps AS feedback
            JOIN agent_action_steps AS source
              ON source.step_id = json_extract(feedback.user_message_json, '$.feedback_source_step_id')
            WHERE feedback.step_id = ?
            """,
            (accepted.json()["step_id"],),
        ).fetchone()
    assert stored is not None
    assert (
        parse_action_user_message(stored[0]).feedback_source_step_id == source.step_id
    )
    assert stored[1:] == ("Use a green cover.", active_process_id, source.process_id)

    retried = client.post(MESSAGES_PATH, json=correction)
    assert retried.status_code == 200
    assert retried.json()["step_id"] == accepted.json()["step_id"]
    message["feedback_source_step_id"] = "changed-source"
    conflict = client.post(MESSAGES_PATH, json=correction)
    assert conflict.status_code == 409
    assert conflict.json() == {"type": "MessageIdentityConflict"}


async def test_submit_rejects_unpublished_mismatched_or_other_action_commentary(
    runtime_client: tuple[TestClient, Path],
) -> None:
    client, db_path = runtime_client
    initial = client.post(
        MESSAGES_PATH, json=_message("initial", "Write a report.")
    ).json()
    payload, preparation = _claim_and_prepare(db_path, claimed_by="worker:source")
    correction = _message(
        "fix-cover",
        "Use a green cover.",
        action_id=initial["action_id"],
        expected_process_id=initial["process_id"],
    )
    message = correction["message"]
    assert isinstance(message, dict)
    message["feedback_source_step_id"] = "draft-commentary"

    def assert_unavailable(
        request: dict[str, object], *, path: str = MESSAGES_PATH
    ) -> None:
        rejected = client.post(path, json=request)
        assert rejected.status_code == 422, rejected.text
        assert rejected.json() == {
            "type": "ActionMessageValidationError",
            "field": "message.feedback_source_step_id",
            "reason": "invalid",
            "limit": None,
            "unit": None,
        }

    assert_unavailable(correction)  # The step does not exist at acceptance.
    source = await _commit_feedback_source(db_path, payload, preparation)

    def read_commentary() -> dict[str, object]:
        return next(
            entry
            for run in _read_state(client, source.action_id)["runs"]
            for entry in run["entries"]
            if entry["step_id"] == source.step_id
        )

    before_publication = read_commentary()
    assert before_publication == {
        "step_kind": "assistant",
        "step_id": source.step_id,
        "step_number": source.step_number,
        "content": "The report currently uses a red cover.",
    }
    assert_unavailable(correction)  # The step exists but has no publication.
    assert append_local_action_step_event(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        process_id=source.process_id,
        payload=source.model_copy(update={"process_id": "other-run"}).model_dump(
            mode="json"
        ),
    )
    assert_unavailable(correction)
    assert read_commentary() == before_publication
    assert append_local_action_step_event(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        process_id=source.process_id,
        payload=source.model_dump(mode="json"),
    )
    assert read_commentary() == {
        **before_publication,
        "feedback_source_step_id": source.step_id,
    }
    other_action = client.post(
        MESSAGES_PATH, json=_message("other-request", "Write another report.")
    ).json()
    _claim_and_prepare(db_path, claimed_by="worker:other")
    other = _message(
        "other-fix",
        "Use a blue cover.",
        action_id=other_action["action_id"],
        expected_process_id=other_action["process_id"],
    )
    other["message"] = dict(message, message_id="other-fix")
    assert_unavailable(other)
    new = _message("new-with-source", "Open a new report.")
    new["message"] = dict(message, message_id="new-with-source")
    assert_unavailable(new)
    app = client.app
    assert isinstance(app, FastAPI)
    other_owner = "user-2"
    other_owner_path = f"/v1/agents/users/{other_owner}/actions/messages"
    import_desktop_session(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        user_id=other_owner,
        desktop_access_token="header.payload.signature",
        expires_at="2099-01-01T00:00:00Z",
        session_version="2",
    )
    app.dependency_overrides[get_current_user_id_from_token] = lambda: other_owner
    try:
        foreign = client.post(
            other_owner_path, json=_message("foreign-request", "Write a short report.")
        )
        assert foreign.status_code == 200, foreign.text
        foreign_action = foreign.json()
        foreign_request = _message(
            "foreign-fix",
            "Use a blue cover.",
            action_id=foreign_action["action_id"],
            expected_process_id=foreign_action["process_id"],
        )
        foreign_request["message"] = dict(message, message_id="foreign-fix")
        assert_unavailable(foreign_request, path=other_owner_path)
    finally:
        reset_desktop_session_store()
        _import_session(db_path)
        app.dependency_overrides[get_current_user_id_from_token] = lambda: USER_ID
    with closing(sqlite3.connect(db_path)) as connection:
        assert connection.execute(
            """SELECT COUNT(*) FROM agent_action_steps
            WHERE user_message_id IN ('fix-cover', 'other-fix', 'new-with-source', 'foreign-fix')"""
        ).fetchone() == (0,)


@pytest.mark.parametrize("reply", [False, True])
async def test_success_then_followup_projects_two_runs_and_one_history_item(
    runtime_client: tuple[TestClient, Path],
    reply: bool,
) -> None:
    client, db_path = runtime_client
    fixture = (
        Path(__file__).resolve().parents[3]
        / "frontend/tests/fixtures/action_conversation_v2.json"
    ).read_text(encoding="utf-8")
    page = ActionConversationPage.model_validate_json(fixture, strict=True)
    assert json.loads(page.model_dump_json()) == json.loads(fixture)

    request = _message("message-1", "最初の依頼")
    if reply:
        _insert_reply_source(db_path)
        request["target"] = {"kind": "new", "reply_to_suggestion_id": "comment-1"}
    first = client.post(MESSAGES_PATH, json=request)
    assert first.status_code == 200
    first_result = first.json()
    first_payload, first_preparation = _claim_and_prepare(
        db_path, claimed_by="worker:first"
    )
    final_output = "最初の回答"
    completed_at = now_utc_iso()
    checkpoint = _terminal_checkpoint(
        first_preparation, first_payload["action_id"], completed_at, final_output
    )
    _insert_private_tool_state(db_path, first_result["action_id"], checkpoint)
    terminal = build_finalize_action_terminal_command(
        process_completed_event_id="event-first-completed",
        suggestion_id=first_preparation.context.suggestion_id,
        user_id=USER_ID,
        command_id=first_preparation.context.command_id,
        process_id=first_payload["process_id"],
        action_id=first_payload["action_id"],
        accepted_at=first_preparation.context.accepted_at,
        completed_at=completed_at,
        action_status="success",
        final_output=final_output,
        memory_draft_json=_memory_draft_json(
            db_path, first_payload["action_id"], final_output
        ),
    )
    await ActionTerminalRepository(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
    ).finalize_action_job_terminal(
        command=terminal,
        job_id=first_payload["job_id"],
        runtime_state_checkpoint=checkpoint,
    )
    if reply:
        with sqlite3.connect(db_path) as connection:
            start, end = connection.execute(
                "SELECT json_extract(payload_json, '$.turn_start_step_number'), json_extract(payload_json, '$.turn_end_step_number') "
                "FROM hook_inbox WHERE event_name = ? AND json_extract(payload_json, '$.action_id') = ?",
                (ActionTurnEnded.NAME, first_result["action_id"]),
            ).fetchone()
        memory_tools = AgentExperienceActionHistoryTools(
            db_path=db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            user_id=USER_ID,
            turns=(ActionTurnWindow(first_result["action_id"], start, end),),
        )
        call = ReactToolCall(
            tool_name="history_fetch",
            tool_args={
                "action_id": first_result["action_id"],
                "refs": ["S-1-ASSISTANT"],
            },
            tool_call_envelope=ToolCallEnvelope(
                tool_id="history_fetch", reason=None, args={}
            ),
        )
        evidence = await memory_tools.fetch_history(call, 1)
        assert evidence.status == "success", evidence.output
        assert "**先ほどの発言**" in json.dumps(evidence.output, ensure_ascii=False)
    completed = client.get(
        f"/v1/agents/users/{USER_ID}/actions/{first_result['action_id']}/state",
        params={"limit": 100},
    )
    assert completed.status_code == 200
    completed_json = completed.json()
    assert completed_json["action"]["status"] == "success"
    assert completed_json["runs"][0]["final_output"] == final_output
    completed_history = client.get(
        "/api/agent/history", params={"limit": 25, "status": "all"}
    )
    assert completed_history.status_code == 200
    assert (
        completed_json["runs"][0]["completion_event_id"]
        == completed_history.json()["items"][0]["latest_completion_event_id"]
        == "event-first-completed"
    )
    entries = completed_json["runs"][0]["entries"]
    assert [(entry["step_kind"], entry.get("label")) for entry in entries] == [
        ("tool", "read"),
        ("user", None),
        *([("assistant", None)] if reply else []),
    ]
    # The row says what the step acted on; the rest of its arguments stay private.
    assert entries[0]["subject"] == VISIBLE_TOOL_SUBJECT
    assert [entry["content"] for entry in entries if entry["step_kind"] == "user"] == [
        "最初の依頼"
    ]
    assert PRIVATE_THINKING not in completed.text
    assert PRIVATE_TOOL_INPUT not in completed.text

    followup = client.post(
        MESSAGES_PATH,
        json=_message(
            "message-2",
            "追加の依頼",
            action_id=first_result["action_id"],
            expected_process_id=None,
        ),
    )
    assert followup.status_code == 200, followup.text
    followup_result = followup.json()
    second_payload, second_preparation = _claim_and_prepare(
        db_path, claimed_by="worker:followup"
    )
    if reply:
        assert [
            message.content
            for message in second_preparation.context.preceding_assistant_messages
        ] == ["**先ほどの発言**"]
    assert followup_result["process_id"] == second_payload["process_id"]
    # A run after one that ended on its own is told nothing about a stop.
    assert second_preparation.context.stopped_run_note is None

    current = _read_state(client, first_result["action_id"])
    assert current["action"] == {
        "action_id": first_result["action_id"],
        "suggestion_id": None,
        "approved_suggestion": None,
        "status": "processing",
        "latest_run_id": followup_result["process_id"],
        "resumable": False,
    }
    assert [(run["run_id"], run["status"]) for run in current["runs"]] == [
        (followup_result["process_id"], "running")
    ]
    assert current["runs"][0]["completion_event_id"] is None
    older = _read_state(client, first_result["action_id"], current["next_cursor"])
    assert older["runs"][0]["completion_event_id"] == "event-first-completed"
    assert [
        (run["run_id"], run["status"], run["final_output"]) for run in older["runs"]
    ] == [(first_result["process_id"], "success", final_output)]
    contents = [
        entry["content"]
        for page in (current, older)
        for run in page["runs"]
        for entry in run["entries"]
        if entry["step_kind"] == "user"
    ]
    assert contents == ["追加の依頼", "最初の依頼"]
    assert [
        entry["content"]
        for run in older["runs"]
        for entry in run["entries"]
        if entry["step_kind"] == "assistant"
    ] == (["**先ほどの発言**"] if reply else [])

    history = client.get("/api/agent/history", params={"limit": 25, "status": "all"})
    assert history.status_code == 200
    assert [
        (item["kind"], item["action_id"], item["title"], item["status"])
        for item in history.json()["items"]
    ] == [
        (
            "conversation",
            first_result["action_id"],
            # A conversation begun by replying keeps the replied suggestion as its title.
            "**先ほどの発言**" if reply else "最初の依頼",
            "running",
        )
    ]

    if reply:
        bootstrap = client.get("/api/agent/history/comment-1/overlay-bootstrap")
        assert bootstrap.json()["snapshot"]["actionId"] == first_result["action_id"]
        second_completed_at = now_utc_iso()
        await ActionTerminalRepository(
            db_path=db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
        ).finalize_action_job_terminal(
            command=replace(
                terminal,
                process_completed_event_id="event-second-completed",
                command_id=second_preparation.context.command_id,
                process_id=second_payload["process_id"],
                accepted_at=second_preparation.context.accepted_at,
                completed_at=second_completed_at,
                final_output="次の回答",
                memory_draft_json=_memory_draft_json(
                    db_path, first_result["action_id"], "次の回答"
                ),
            ),
            job_id=second_payload["job_id"],
            runtime_state_checkpoint=_terminal_checkpoint(
                second_preparation,
                first_result["action_id"],
                second_completed_at,
                "次の回答",
                preceding=(first_preparation,),
            ),
        )
        with sqlite3.connect(db_path) as connection:
            starts = connection.execute(
                "SELECT json_extract(payload_json, '$.turn_start_step_number') AS start FROM hook_inbox "
                "WHERE event_name = ? AND json_extract(payload_json, '$.action_id') = ? ORDER BY start",
                (ActionTurnEnded.NAME, first_result["action_id"]),
            ).fetchall()
        assert starts == [(1,), (second_preparation.context.user_step_number,)]


def test_a_not_executed_followup_leaves_the_stopped_run_resumable(
    runtime_client: tuple[TestClient, Path],
) -> None:
    client, db_path = runtime_client
    started = client.post(
        MESSAGES_PATH, json=_message("message-running", "実行する")
    ).json()
    payload, preparation = _claim_and_prepare(db_path, claimed_by="worker:running")
    action_id = str(started["action_id"])
    _insert_private_tool_state(
        db_path,
        action_id,
        _terminal_checkpoint(preparation, str(payload["action_id"]), now_utc_iso(), ""),
    )
    canceled = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={"reason": "user_stop"},
    )
    assert canceled.status_code == 202, canceled.text
    assert _read_state(client, action_id)["action"]["resumable"] is True

    late = client.post(
        MESSAGES_PATH,
        json=_message(
            "message-late",
            "停止後の指示",
            action_id=action_id,
            expected_process_id=str(started["process_id"]),
        ),
    )
    # The stop fence never executes this message, so it cannot be the turn the
    # Action owes an answer to — the stop it replaced stays the one to continue.
    assert late.json()["disposition"] == "not_executed"
    assert _read_state(client, action_id)["action"]["resumable"] is True


def test_a_stop_for_another_run_leaves_the_current_run_running(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """A Stop pressed on a run the window no longer shows must not stop the next one."""

    client, db_path = runtime_client
    started = client.post(
        MESSAGES_PATH, json=_message("message-running", "実行する")
    ).json()
    _claim_and_prepare(db_path, claimed_by="worker:running")
    action_id = str(started["action_id"])

    stale = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={"reason": "user_stop", "expected_process_id": "another-run"},
    )
    assert stale.status_code == 409, stale.text
    assert _read_state(client, action_id)["action"]["status"] == "processing"

    current = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={
            "reason": "user_stop",
            "expected_process_id": str(started["process_id"]),
        },
    )
    assert current.status_code == 202, current.text
    assert _read_state(client, action_id)["action"]["status"] == "canceled"


def test_a_checkpoint_this_build_cannot_restore_is_not_resumable(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """A Resume this build would refuse must not be offered in the first place.

    ``resume_service`` rejects any checkpoint whose version is not the current one,
    so a read model that only asks whether some checkpoint exists would show 「再開」
    on a conversation that cannot continue.
    """

    client, db_path = runtime_client
    started = client.post(
        MESSAGES_PATH, json=_message("message-running", "実行する")
    ).json()
    payload, preparation = _claim_and_prepare(db_path, claimed_by="worker:running")
    action_id = str(started["action_id"])
    _insert_private_tool_state(
        db_path,
        action_id,
        _terminal_checkpoint(preparation, str(payload["action_id"]), now_utc_iso(), ""),
    )
    canceled = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={"reason": "user_stop"},
    )
    assert canceled.status_code == 202, canceled.text
    assert _read_state(client, action_id)["action"]["resumable"] is True

    # The upgrade that raises the checkpoint version leaves the old rows behind;
    # resume_service refuses them with ACTION_RESUME_CHECKPOINT_INVALID.
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            UPDATE agent_action_steps
            SET runtime_state_checkpoint_version = ?
            WHERE action_id = ? AND runtime_state_checkpoint IS NOT NULL
            """,
            (RUNTIME_STATE_CHECKPOINT_VERSION - 1, action_id),
        )

    assert _read_state(client, action_id)["action"]["resumable"] is False
    # The read model and the submit boundary must agree: what the conversation
    # refuses to offer, the boundary refuses to accept.
    refused = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/resume",
        json={"message_id": "message-resume"},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["type"] == "ActionConflict"


def test_stop_fences_late_message_and_replay_does_not_create_runtime(
    runtime_client: tuple[TestClient, Path],
) -> None:
    client, db_path = runtime_client
    started_response = client.post(
        MESSAGES_PATH, json=_message("message-running", "実行する")
    )
    assert started_response.status_code == 200
    started = started_response.json()
    _claim_and_prepare(db_path, claimed_by="worker:running")
    steer_body = _message(
        "message-steer",
        "実行中の追加指示",
        action_id=started["action_id"],
        expected_process_id=started["process_id"],
    )
    steer = client.post(MESSAGES_PATH, json=steer_body)
    assert steer.status_code == 200
    assert steer.json()["disposition"] == "pending"

    canceled = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{started['action_id']}/cancel",
        json={"reason": "user_stop"},
    )
    assert canceled.status_code == 202
    late_body = _message(
        "message-late",
        "停止後の古い指示",
        action_id=started["action_id"],
        expected_process_id=started["process_id"],
    )
    late = client.post(MESSAGES_PATH, json=late_body)
    assert late.status_code == 200
    assert late.json()["disposition"] == "not_executed"
    with sqlite3.connect(db_path) as connection:
        before_replay = connection.execute(
            """
            SELECT
              (SELECT COUNT(*) FROM processes WHERE action_id = ?),
              (SELECT COUNT(*) FROM jobs WHERE logical_key = ?)
            """,
            (started["action_id"], started["action_id"]),
        ).fetchone()

    reset_desktop_session_store()
    _import_session(db_path)
    replay = client.post(MESSAGES_PATH, json=late_body)
    assert replay.status_code == 200
    assert replay.json() == late.json()
    with sqlite3.connect(db_path) as connection:
        after_replay = connection.execute(
            """
            SELECT
              (SELECT COUNT(*) FROM processes WHERE action_id = ?),
              (SELECT COUNT(*) FROM jobs WHERE logical_key = ?)
            """,
            (started["action_id"], started["action_id"]),
        ).fetchone()
    assert before_replay == after_replay == (1, 1)

    state = _read_state(client, started["action_id"])
    assert state["action"]["status"] == "canceled"
    assert state["runs"][0]["status"] == "canceled"
    unadopted = _read_state(client, started["action_id"], state["next_cursor"])[
        "unadopted_messages"
    ]
    assert [(item["message_id"], item["status"]) for item in unadopted] == [
        ("message-late", "not_executed"),
        ("message-steer", "not_executed"),
    ]


def _stop_a_started_action(
    client: TestClient, db_path: Path, *, message_id: str
) -> tuple[dict[str, object], ActionJobPreparation]:
    """Start one Action, give it a restorable checkpoint, and stop it."""

    started = client.post(MESSAGES_PATH, json=_message(message_id, "実行する")).json()
    payload, preparation = _claim_and_prepare(db_path, claimed_by="worker:running")
    action_id = str(started["action_id"])
    _insert_private_tool_state(
        db_path,
        action_id,
        _terminal_checkpoint(preparation, str(payload["action_id"]), now_utc_iso(), ""),
    )
    canceled = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={"reason": "user_stop"},
    )
    assert canceled.status_code == 202, canceled.text
    assert _read_state(client, action_id)["action"]["resumable"] is True
    return started, preparation


def _resume(client: TestClient, action_id: str, message_id: str) -> object:
    return client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/resume",
        json={"message_id": message_id},
    )


def test_resume_opens_a_new_run_the_stop_control_can_reach(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """Stop must reach the run 「再開」 started, not the one it continued.

    The Stop control sends the conversation's ``latest_run_id``. A resume that
    kept the stopped run's identity would leave that field naming a canceled
    run, so pressing Stop again would do nothing to the run that is working.
    """

    client, db_path = runtime_client
    started, _ = _stop_a_started_action(client, db_path, message_id="message-running")
    action_id = str(started["action_id"])

    resumed = _resume(client, action_id, "message-resume")
    assert resumed.status_code == 200, resumed.text
    resumed_run = resumed.json()
    assert resumed_run["disposition"] == "started"
    assert resumed_run["process_id"] != started["process_id"]

    state = _read_state(client, action_id)
    assert state["action"]["status"] == "queued"
    assert state["action"]["latest_run_id"] == resumed_run["process_id"]
    assert state["action"]["resumable"] is False

    stopped_again = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={"reason": "user_stop"},
    )
    assert stopped_again.status_code == 202, stopped_again.text
    after_stop = _read_state(client, action_id)
    assert after_stop["action"]["status"] == "canceled"
    assert [(run["run_id"], run["status"]) for run in after_stop["runs"]] == [
        (resumed_run["process_id"], "canceled")
    ]


@pytest.mark.parametrize("opened_by", ("resume", "message"))
def test_the_run_after_a_stop_is_told_which_subagents_were_stopped(
    runtime_client: tuple[TestClient, Path],
    opened_by: str,
) -> None:
    """The run a Resume or a later message opens learns what the Stop ended.

    Its subagents stopped with the run and do not continue by themselves, so
    the parent is told which they were and how to continue one.
    """

    client, db_path = runtime_client
    started = client.post(
        MESSAGES_PATH, json=_message("message-running", "実行する")
    ).json()
    payload, preparation = _claim_and_prepare(db_path, claimed_by="worker:running")
    action_id = str(started["action_id"])
    _insert_private_tool_state(
        db_path,
        action_id,
        _terminal_checkpoint(preparation, action_id, now_utc_iso(), ""),
    )
    child = build_action_subagent_job_payload(
        {
            "job_id": "child-job",
            "process_id": "child-process",
            "user_id": USER_ID,
            "action_id": action_id,
            "parent_process_id": str(payload["process_id"]),
            "inference_profile_id": SUBAGENT_MODEL_SETTINGS[0].profile_id,
            "action_context": "parent context",
            "task": "Survey the API boundary\nRead src/api and report the routes.",
            "context_refs": [],
            "resource_claim_ids": [],
        }
    )
    with sqlite3.connect(db_path) as connection:
        configure_connection(connection, BUSY_TIMEOUT_MS)
        with connection:
            enqueue_action_subagent_job_in_connection(
                connection=connection, payload=child, scheduled_at=now_utc_iso()
            )
    stopped = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={"reason": "user_stop"},
    )
    assert stopped.status_code == 202, stopped.text

    opened = (
        _resume(client, action_id, "message-resume")
        if opened_by == "resume"
        else client.post(
            MESSAGES_PATH,
            json=_message("message-next", "続けて", action_id=action_id),
        )
    )
    assert opened.status_code == 200, opened.text
    _, next_run = _claim_and_prepare(db_path, claimed_by="worker:next")

    subagents = (
        f"{ACTION_STOPPED_SUBAGENTS_NOTE}\n- child-process: Survey the API boundary"
    )
    assert next_run.context.stopped_run_note == (
        subagents
        if opened_by == "resume"
        else f"{ACTION_STOPPED_RUN_NOTE}\n\n{subagents}"
    )


def test_resume_is_never_shown_as_a_message(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """The user pressed a button, so no message may appear for it anywhere.

    The turn still needs its USER row — that is what opens a run — and the row's
    text is what the model reads, so it must be excluded by the projection
    rather than left unwritten.
    """

    client, db_path = runtime_client
    started, _ = _stop_a_started_action(client, db_path, message_id="message-running")
    action_id = str(started["action_id"])
    resumed_run = _resume(client, action_id, "message-resume").json()

    state = client.get(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/state", params={"limit": 100}
    )
    assert ACTION_RESUME_REQUEST_TEXT not in state.text
    page = state.json()
    assert [(run["run_id"], run["entries"]) for run in page["runs"]] == [
        (resumed_run["process_id"], [])
    ]
    older = _read_state(client, action_id, page["next_cursor"])
    assert [
        entry["content"]
        for run in older["runs"]
        for entry in run["entries"]
        if entry["step_kind"] == "user"
    ] == ["実行する"]
    assert older["unadopted_messages"] == []
    assert "message-resume" not in state.text + json.dumps(older)

    # Nor may it be found by searching the conversation list.
    history = client.get(
        "/api/agent/history",
        params={"limit": 25, "status": "all", "search_text": "stopped this run"},
    )
    assert history.status_code == 200, history.text
    assert history.json()["items"] == []


async def test_a_resumed_run_reaches_its_own_terminal(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """The resumed run must be able to commit a terminal of its own.

    The Action-terminal Memory trigger is keyed by the turn's last step number,
    so a resume that continued the stopped turn would collide with the trigger
    that turn's cancel already wrote and the terminal could never commit.
    """

    client, db_path = runtime_client
    started, first = _stop_a_started_action(
        client, db_path, message_id="message-running"
    )
    action_id = str(started["action_id"])
    resumed_run = _resume(client, action_id, "message-resume").json()

    payload, preparation = _claim_and_prepare(db_path, claimed_by="worker:resume")
    assert payload["process_id"] == resumed_run["process_id"]
    assert preparation.context.user_message.content == ACTION_RESUME_REQUEST_TEXT
    final_output = "再開後の回答"
    completed_at = now_utc_iso()
    checkpoint = _terminal_checkpoint(
        preparation,
        str(payload["action_id"]),
        completed_at,
        final_output,
        preceding=(first,),
    )
    terminal = build_finalize_action_terminal_command(
        process_completed_event_id="event-resume-completed",
        suggestion_id=preparation.context.suggestion_id,
        user_id=USER_ID,
        command_id=preparation.context.command_id,
        process_id=str(payload["process_id"]),
        action_id=action_id,
        accepted_at=preparation.context.accepted_at,
        completed_at=completed_at,
        action_status="success",
        final_output=final_output,
        memory_draft_json=_memory_draft_json(db_path, action_id, final_output),
    )
    await ActionTerminalRepository(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
    ).finalize_action_job_terminal(
        command=terminal,
        job_id=str(payload["job_id"]),
        runtime_state_checkpoint=checkpoint,
    )

    state = _read_state(client, action_id)
    assert state["action"]["status"] == "success"
    assert [
        (run["run_id"], run["status"], run["final_output"]) for run in state["runs"]
    ] == [(resumed_run["process_id"], "success", final_output)]
    with sqlite3.connect(db_path) as connection:
        source_ids = [
            row[0]
            for row in connection.execute(
                "SELECT json_extract(payload_json, '$.source_id') FROM hook_inbox "
                "WHERE event_name = ? AND json_extract(payload_json, '$.action_id') = ? ORDER BY delivery_id",
                (ActionTurnEnded.NAME, action_id),
            )
        ]
    # The stop and the resumed turn each own a turn, so neither key is the other.
    assert len(source_ids) == len(set(source_ids)) == 2


def test_resume_is_refused_when_the_action_is_not_stopped(
    runtime_client: tuple[TestClient, Path],
) -> None:
    client, db_path = runtime_client
    started = client.post(
        MESSAGES_PATH, json=_message("message-running", "実行する")
    ).json()
    _claim_and_prepare(db_path, claimed_by="worker:running")

    refused = _resume(client, str(started["action_id"]), "message-resume")
    assert refused.status_code == 409, refused.text
    assert refused.json()["type"] == "ExpectedProcessConflict"


def test_a_message_the_stopped_run_never_took_runs_before_the_next_one(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """Stop → queued message → new message: both run, in the order sent.

    Stop records the queued message as not executed rather than starting a run
    for it. The next run the user starts takes it first, so it is never left
    behind the newer message, unrun.
    """

    client, db_path = runtime_client
    started, queued = _stop_with_a_queued_message(client, db_path)
    action_id = str(started["action_id"])

    followup = client.post(
        MESSAGES_PATH,
        json=_message("message-next", "次の指示", action_id=action_id),
    ).json()
    assert followup["disposition"] == "started", followup

    assert _all_unadopted(client, action_id) == []
    new_run = _read_state(client, action_id)["runs"][0]
    assert new_run["run_id"] == followup["process_id"]
    # Newest first, as pages list them: the queued message comes before.
    assert [
        (entry["message_id"], entry["step_number"], entry["status"])
        for entry in new_run["entries"]
        if entry["step_kind"] == "user"
    ] == [("message-next", 3, "adopted"), ("message-queued", 2, "adopted")]
    # A retry of the queued send now answers with the run that took it.
    replay = client.post(
        MESSAGES_PATH,
        json=_message(
            "message-queued",
            "実行中に送った指示",
            action_id=action_id,
            expected_process_id=str(started["process_id"]),
        ),
    ).json()
    assert (replay["disposition"], replay["process_id"]) == (
        "started",
        followup["process_id"],
    )

    # As a hand-off does, the run starts at its earliest message and continues
    # from a checkpoint that already holds every message of its turn.
    payload, next_preparation = _claim_and_prepare(db_path, claimed_by="worker:next")
    assert payload["process_id"] == followup["process_id"]
    assert next_preparation.context.user_message.message_id == "message-queued"
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        lineage = resolve_action_process_lineage_in_connection(
            connection=connection,
            user_id=USER_ID,
            action_id=action_id,
            process_id=str(followup["process_id"]),
        )
        (queued_sequence,) = connection.execute(
            "SELECT accepted_sequence FROM agent_action_steps WHERE step_id = ?",
            (queued["step_id"],),
        ).fetchone()
    # Its root is the message it continues from, which recovery anchors on.
    assert lineage.root_accepted_sequence == queued_sequence
    with sqlite3.connect(db_path) as connection:
        (checkpoint_json,) = connection.execute(
            """SELECT runtime_state_checkpoint FROM agent_action_steps
               WHERE action_id = ? AND runtime_state_checkpoint IS NOT NULL
               ORDER BY step_number DESC LIMIT 1""",
            (action_id,),
        ).fetchone()
    checkpoint = json.loads(checkpoint_json)
    assert checkpoint["step"] == 4
    assert [
        entry.get("user_request_text")
        for entry in checkpoint["history_by_scope"]["S"]
        if entry["step_type"] == "user_request"
    ] == ["最初", "実行中に送った指示", "次の指示"]


def test_resume_runs_the_message_the_stopped_run_never_took(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """Queued message → Stop → Resume: the resumed run answers the queued message.

    "Send now" is this sequence: it stops the run a waiting message was sent to
    and resumes, so the message the Stop left untaken must be the resumed run's.
    """

    client, db_path = runtime_client
    started, _ = _stop_with_a_queued_message(client, db_path)
    action_id = str(started["action_id"])

    resumed = _resume(client, action_id, "message-resume").json()
    assert resumed["disposition"] == "started", resumed

    assert _all_unadopted(client, action_id) == []
    new_run = _read_state(client, action_id)["runs"][0]
    assert new_run["run_id"] == resumed["process_id"]
    # The resume note itself is never shown.
    assert [
        (entry["message_id"], entry["status"])
        for entry in new_run["entries"]
        if entry["step_kind"] == "user"
    ] == [("message-queued", "adopted")]

    payload, preparation = _claim_and_prepare(db_path, claimed_by="worker:resume")
    assert payload["process_id"] == resumed["process_id"]
    assert preparation.context.user_message.message_id == "message-queued"
    with sqlite3.connect(db_path) as connection:
        (checkpoint_json,) = connection.execute(
            """SELECT runtime_state_checkpoint FROM agent_action_steps
               WHERE action_id = ? AND runtime_state_checkpoint IS NOT NULL
               ORDER BY step_number DESC LIMIT 1""",
            (action_id,),
        ).fetchone()
    assert [
        entry.get("user_request_text")
        for entry in json.loads(checkpoint_json)["history_by_scope"]["S"]
        if entry["step_type"] == "user_request"
    ] == ["最初", "実行中に送った指示", ACTION_RESUME_REQUEST_TEXT]


def _stop_with_a_queued_message(
    client: TestClient, db_path: Path
) -> tuple[dict[str, object], dict[str, object]]:
    """Start a run, queue a message for its next THINK, and stop it before then."""

    started = client.post(MESSAGES_PATH, json=_message("message-first", "最初")).json()
    action_id = str(started["action_id"])
    _, preparation = _claim_and_prepare(db_path, claimed_by="worker:first")
    _checkpoint_the_running_turn(
        db_path, action_id, str(started["step_id"]), preparation
    )
    queued = client.post(
        MESSAGES_PATH,
        json=_message(
            "message-queued",
            "実行中に送った指示",
            action_id=action_id,
            expected_process_id=str(started["process_id"]),
        ),
    ).json()
    assert queued["disposition"] == "pending"
    stopped = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={"reason": "user_stop"},
    )
    assert stopped.status_code == 202, stopped.text
    assert [
        (message["message_id"], message["status"])
        for message in _all_unadopted(client, action_id)
    ] == [("message-queued", "runs_with_next_message")]
    return started, queued


def _all_unadopted(client: TestClient, action_id: str) -> list[dict[str, object]]:
    messages: list[dict[str, object]] = []
    cursor: str | None = None
    while True:
        page = _read_state(client, action_id, cursor)
        messages.extend(page["unadopted_messages"])
        cursor = page["next_cursor"]
        if cursor is None:
            return messages


def _checkpoint_the_running_turn(
    db_path: Path, action_id: str, user_step_id: str, preparation: ActionJobPreparation
) -> None:
    """The running turn's checkpoint, on its USER step as adoption writes it."""

    with sqlite3.connect(db_path) as connection, connection:
        connection.execute(
            """UPDATE agent_action_steps SET runtime_state_checkpoint = ?,
               runtime_state_checkpoint_version = ? WHERE step_id = ?""",
            (
                json.dumps(
                    _terminal_checkpoint(preparation, action_id, now_utc_iso(), "")
                ),
                RUNTIME_STATE_CHECKPOINT_VERSION,
                user_step_id,
            ),
        )


def _stop(client: TestClient, action_id: str) -> None:
    stopped = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={"reason": "user_stop"},
    )
    assert stopped.status_code == 202, stopped.text


def _stop_runs_before_they_checkpoint(
    client: TestClient, db_path: Path, *, early_stops: int
) -> tuple[str, list[str]]:
    """Checkpoint and stop one run, then stop ``early_stops`` runs before they
    write a checkpoint of their own, as a Stop during the first model call does.

    Returns the Action and the messages those runs took without answering.
    """

    started = client.post(MESSAGES_PATH, json=_message("message-first", "最初")).json()
    action_id = str(started["action_id"])
    _, first = _claim_and_prepare(db_path, claimed_by="worker:first")
    _checkpoint_the_running_turn(db_path, action_id, str(started["step_id"]), first)
    _stop(client, action_id)
    unanswered: list[str] = []
    for index in range(early_stops):
        content = f"止めた指示{index}"
        sent = client.post(
            MESSAGES_PATH,
            json=_message(f"message-early-{index}", content, action_id=action_id),
        )
        assert sent.status_code == 200, sent.text
        _claim_and_prepare(db_path, claimed_by=f"worker:early-{index}")
        _stop(client, action_id)
        unanswered.append(content)
        assert _read_state(client, action_id)["action"]["resumable"] is True
    return action_id, unanswered


async def _resolve_next_run(
    db_path: Path, action_id: str, preparation: ActionJobPreparation
) -> ActionAgentState:
    """The state the run ``preparation`` opens starts from, as the runtime loads it."""

    context = preparation.context
    resume = await LocalActionRepository(
        db_path=db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
    ).get_runtime_resume_context_for_user_step(
        user_id=USER_ID,
        action_id=action_id,
        current_user_step_number=context.user_step_number,
    )
    assert resume.data is not None
    return ActionResumeService(
        ResumeDeps(
            logger=logging.getLogger(__name__),
            load_approval_session_by_request=lambda _user_id, _request_id: None,
            build_agent_error=lambda **values: AgentError(severity="error", **values),
            now_provider=now_utc_iso,
        )
    ).resolve_initial_state(
        request=ActionAgentRequest(
            user_id=USER_ID,
            suggestion_id=context.suggestion_id,
            action_id=action_id,
            user_step_id=context.user_step_id,
            user_step_number=context.user_step_number,
            user_step_local_step_number=context.user_step_local_step_number,
            user_step_short_id=context.user_step_short_id,
            user_step_created_at=context.user_step_created_at,
            user_message=context.user_message,
            preceding_assistant_messages=context.preceding_assistant_messages,
            execution_target=context.execution_target,
        ),
        started_at=now_utc_iso(),
        state_config={
            "max_steps": 25,
            "max_tool_steps": 25,
            "token_budget": None,
            "prompt_name": "action/executing",
            "prompt_version": "1.0",
            "cancel_check_max_consecutive_failures": 3,
            "cancel_check_failure_grace_seconds": 60,
        },
        token_budget=None,
        checkpoint_row=RepositoryResult(data=resume.data.checkpoint_row),
        intervening_user_steps=resume.data.intervening_user_steps,
    )


def _user_texts(entries: list[dict[str, object]]) -> list[object]:
    return [
        entry.get("user_request_text")
        for entry in entries
        if entry["step_type"] == "user_request"
    ]


@pytest.mark.parametrize("early_stops", [1, 2])
async def test_a_stop_before_the_run_checkpoints_still_takes_the_next_message(
    runtime_client: tuple[TestClient, Path],
    early_stops: int,
) -> None:
    """A Stop during a run's first model call must not lock the conversation.

    That run wrote no checkpoint, so its message comes after the newest one. The
    next run restores that checkpoint and replays every such message, in the
    order sent, before its own.
    """

    client, db_path = runtime_client
    action_id, unanswered = _stop_runs_before_they_checkpoint(
        client, db_path, early_stops=early_stops
    )

    followup = client.post(
        MESSAGES_PATH, json=_message("message-next", "次の指示", action_id=action_id)
    )
    assert followup.status_code == 200, followup.text
    assert followup.json()["disposition"] == "started"
    _, preparation = _claim_and_prepare(db_path, claimed_by="worker:next")
    assert preparation.context.user_message.content == "次の指示"

    resolved = await _resolve_next_run(db_path, action_id, preparation)
    assert resolved["status"] == "processing"
    assert _user_texts(resolved["history_by_scope"]["S"]) == ["最初", *unanswered]
    # The run's own message is the next step after them.
    assert resolved["step"] == preparation.context.user_step_number


async def test_a_message_queued_on_a_run_stopped_before_it_checkpoints_runs_next(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """Adoption replays the stopped run's message before the one queued on it."""

    client, db_path = runtime_client
    action_id, unanswered = _stop_runs_before_they_checkpoint(
        client, db_path, early_stops=0
    )
    sent = client.post(
        MESSAGES_PATH,
        json=_message("message-early", "止めた指示", action_id=action_id),
    ).json()
    _claim_and_prepare(db_path, claimed_by="worker:early")
    queued = client.post(
        MESSAGES_PATH,
        json=_message(
            "message-queued",
            "実行中に送った指示",
            action_id=action_id,
            expected_process_id=str(sent["process_id"]),
        ),
    ).json()
    assert queued["disposition"] == "pending"
    _stop(client, action_id)

    followup = client.post(
        MESSAGES_PATH, json=_message("message-next", "次の指示", action_id=action_id)
    )
    assert followup.status_code == 200, followup.text
    assert _all_unadopted(client, action_id) == []
    _, preparation = _claim_and_prepare(db_path, claimed_by="worker:next")
    assert preparation.context.user_message.message_id == "message-queued"

    resolved = await _resolve_next_run(db_path, action_id, preparation)
    assert _user_texts(resolved["history_by_scope"]["S"]) == [
        "最初",
        "止めた指示",
        "実行中に送った指示",
        "次の指示",
    ]


async def test_a_first_run_stopped_before_any_checkpoint_starts_the_next_run_fresh(
    runtime_client: tuple[TestClient, Path],
) -> None:
    """With no checkpoint at all, the next run starts fresh and replays the first
    message before its own, as a run after a failed prepare does."""

    client, db_path = runtime_client
    started = client.post(MESSAGES_PATH, json=_message("message-first", "最初")).json()
    action_id = str(started["action_id"])
    _claim_and_prepare(db_path, claimed_by="worker:first")
    _stop(client, action_id)
    assert _read_state(client, action_id)["action"]["resumable"] is True

    followup = client.post(
        MESSAGES_PATH, json=_message("message-next", "次の指示", action_id=action_id)
    )
    assert followup.status_code == 200, followup.text
    assert followup.json()["disposition"] == "started"
    _, preparation = _claim_and_prepare(db_path, claimed_by="worker:next")
    assert preparation.context.user_message.content == "次の指示"

    resolved = await _resolve_next_run(db_path, action_id, preparation)
    assert resolved["status"] == "processing"
    assert _user_texts(resolved["history_by_scope"]["S"]) == ["最初"]
    assert resolved["step"] == preparation.context.user_step_number


def test_an_early_stop_on_a_checkpoint_this_build_cannot_restore_is_refused(
    runtime_client: tuple[TestClient, Path],
) -> None:
    client, db_path = runtime_client
    action_id, _ = _stop_runs_before_they_checkpoint(client, db_path, early_stops=1)
    with sqlite3.connect(db_path) as connection, connection:
        connection.execute(
            """UPDATE agent_action_steps SET runtime_state_checkpoint_version = ?
            WHERE action_id = ? AND runtime_state_checkpoint IS NOT NULL""",
            (RUNTIME_STATE_CHECKPOINT_VERSION - 1, action_id),
        )

    assert _read_state(client, action_id)["action"]["resumable"] is False
    refused = client.post(
        MESSAGES_PATH, json=_message("message-next", "次の指示", action_id=action_id)
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["type"] == "ActionConflict"


_OFFER = "I will check the build each morning until the release."


def _task_turn_running(
    db_path: Path,
) -> tuple[ActionJobRuntimePayload, ActionJobPreparation]:
    """A TODO's task opened its unanswered offer's conversation; its run works."""

    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            f"""
            INSERT INTO agent_suggestions(suggestion_id, user_id, status, answer,
              has_suggestion, interaction_contract, created_at, updated_at)
            VALUES ('offer-1', '{USER_ID}', 'success', '{_OFFER}', 1,
              'action_offer', 'T', 'T');
            INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
              suggestion_id, created_at)
            VALUES ('todo-goal', '{USER_ID}', 'Ship it', 'ai', 'suggestion',
              'offer-1', 'T');
            INSERT INTO user_hooks(user_id, hook_id, origin_todo_id, trigger_json,
              message, last_message_id)
            VALUES ('{USER_ID}', 'task.goal', 'todo-goal', '{{"every": "hour"}}',
              'Check the build.', 'task-turn-1');
            """
        )
    submit_action_message(
        SubmitActionMessageCommand(
            user_id=USER_ID,
            origin="hook",
            hook_turn=ActionHookTurn(hook_id="task.goal", version=1),
            target=NewActionTarget(reply_to_suggestion_id="offer-1"),
            message=ActionUserMessageInput(
                message_id="task-turn-1", content="Check the build."
            ),
        )
    )
    return _claim_and_prepare(db_path, claimed_by="worker:task")


@pytest.mark.parametrize("ending", ["completed", "stopped"])
async def test_an_approval_during_a_tasks_run_leaves_it_ending_stopping_and_restoring(
    runtime_client: tuple[TestClient, Path], ending: str
) -> None:
    # Catches an approval that opens a second conversation for the offer, or
    # that rewrites the provenance of the one a task opened, so its running
    # run no longer finishes, stops or restores; and a retry refused.
    client, db_path = runtime_client
    payload, preparation = _task_turn_running(db_path)
    action_id = str(payload["action_id"])
    approve = SubmitActionMessageCommand(
        user_id=USER_ID,
        target=NewActionTarget(suggestion_id="offer-1"),
        message=ActionUserMessageInput(
            message_id="approval-1",
            content=_OFFER,
            supplement="Yes, and note the slow tests.",
            suggestion_approval=SuggestionApprovalInput(
                suggestion_id="offer-1", approved_at=now_utc_iso()
            ),
        ),
    )
    approval = submit_action_message(approve)
    # It joins the task's run in the conversation the task opened, once.
    assert (approval.action_id, approval.disposition) == (action_id, "pending")
    assert submit_action_message(approve).action_id == action_id
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT action_id, suggestion_id FROM agent_actions"
        ).fetchall() == [(action_id, None)]
    # The Suggestion reads as approved, its conversation the task's.
    snapshot = client.get("/api/agent/history/offer-1/overlay-bootstrap").json()
    assert (
        snapshot["snapshot"]["reactionState"],
        snapshot["snapshot"]["actionId"],
    ) == (
        "accepted",
        action_id,
    )
    _checkpoint_the_running_turn(
        db_path, action_id, preparation.context.user_step_id, preparation
    )
    checkpoint = _terminal_checkpoint(preparation, action_id, now_utc_iso(), "Checked.")

    if ending == "completed":
        completed_at = now_utc_iso()
        await ActionTerminalRepository(
            db_path=db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
        ).finalize_action_job_terminal(
            command=build_finalize_action_terminal_command(
                process_completed_event_id="event-task-completed",
                suggestion_id=preparation.context.suggestion_id,
                user_id=USER_ID,
                command_id=preparation.context.command_id,
                process_id=payload["process_id"],
                action_id=action_id,
                accepted_at=preparation.context.accepted_at,
                completed_at=completed_at,
                action_status="success",
                final_output="Checked.",
                memory_draft_json=_memory_draft_json(db_path, action_id, "Checked."),
            ),
            job_id=payload["job_id"],
            runtime_state_checkpoint=checkpoint,
        )
    else:
        stopped = client.post(
            f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
            json={"reason": "user_stop"},
        )
        assert stopped.status_code == 202, stopped.text
        resumed = _resume(client, action_id, "resume-1")
        assert resumed.status_code == 200, resumed.text

    # The approval's words run next, from the task run's checkpoint, and stop.
    _, following = _claim_and_prepare(db_path, claimed_by="worker:approval")
    assert following.context.user_message.content == "Yes, and note the slow tests."
    assert following.context.suggestion_id is None
    # The review hears the reply as the user's and the offer as what they
    # approved, never as their words.
    with sqlite3.connect(db_path) as connection:
        rows = action_request_rows(connection, user_id=USER_ID, action_id=action_id)
    words, not_by_user = action_request_words(rows, lambda _row: (), lambda _ids: ())
    assert [message.text for _, message in words] == ["Yes, and note the slow tests."]
    assert not_by_user is not None
    assert (not_by_user.source, not_by_user.text) == ("suggestion_accepted", _OFFER)
    stopped = client.post(
        f"/v1/agents/users/{USER_ID}/actions/{action_id}/cancel",
        json={"reason": "user_stop"},
    )
    assert stopped.status_code == 202, stopped.text
    assert _read_state(client, action_id)["action"]["status"] == "canceled"

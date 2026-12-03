"""Deleting a shown Suggestion's TODO dismisses it everywhere the Suggestion is
read again: its popup, its row in the history, and what a reply may do."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketState

import pantaray_agents.dependencies as deps
from pantaray_agents.local_runtime.agent_state import LocalSuggestionRepository
from pantaray_agents.local_runtime.runtime.action_message_models import (
    NewActionTarget,
    StartedActionMessageResult,
    SubmitActionMessageCommand,
)
from pantaray_agents.local_runtime.runtime.action_messages import (
    submit_action_message,
)
from pantaray_agents.local_runtime.runtime.identity import (
    register_logged_out_owner,
    reset_logged_out_owner,
)
from pantaray_agents.local_runtime.runtime.suggestion_acceptance import (
    SuggestionAcceptanceRejected,
    accept_suggestion,
)
from pantaray_agents.local_runtime.storage.migrations import apply_migrations
from pantaray_agents.local_runtime.storage.migrations.specs import (
    load_default_migrations,
)
from pantaray_agents.local_runtime.todos import core
from pantaray_agents.local_runtime.todos.writes import suggestion_todo_id, update_todo
from pantaray_agents.orchestration.overlay.bootstrap import OverlayBootstrapService
from pantaray_agents.orchestration.session.store import InMemorySessionStore
from pantaray_agents.orchestration.ws import suggestion_job_timing
from pantaray_agents.orchestration.ws.handler import WSOrchestrationHandler
from pantaray_agents.orchestration.ws.suggestion_relay import LiveSuggestionProcess
from pantaray_agents.routers import history as history_router
from pantaray_agents.schema.agent.action import ActionUserMessageInput
from pantaray_agents.schema.agent.base import StatusType
from pantaray_agents.schema.agent.suggestion import (
    SuggestionAgentResponse,
    SuggestionInteractionContract,
    SuggestionTodo,
)

USER_ID = "user-1"
SUGGESTION_ID = "sug-1"
TIMESTAMP = "2026-11-16T00:00:00Z"
DELETED_AT = "2026-11-16T01:00:00.000Z"
RESTORED_AT = "2026-11-16T02:00:00.000Z"


@pytest.fixture
def owner() -> Iterator[None]:
    register_logged_out_owner(USER_ID)
    yield
    reset_logged_out_owner()


async def _shown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    contract: SuggestionInteractionContract,
) -> LocalSuggestionRepository:
    """A Suggestion saved and relayed to the popup, as a run delivers it."""

    db_path = tmp_path / "runtime.db"
    apply_migrations(db_path, 1_000, load_default_migrations())
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO users(user_id, ui_language, created_at, updated_at)"
            " VALUES (?, 'ja', ?, ?)",
            (USER_ID, TIMESTAMP, TIMESTAMP),
        )
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")
    repository = LocalSuggestionRepository(
        db_path=str(db_path), busy_timeout_ms=1_000, activity_repository=MagicMock()
    )
    await repository.create_processing_suggestion_row(
        user_id=USER_ID, suggestion_id=SUGGESTION_ID, created_at=TIMESTAMP
    )
    saved = await repository.save_suggestion(
        SuggestionAgentResponse(
            suggestion_id=SUGGESTION_ID,
            user_id=USER_ID,
            created_at=TIMESTAMP,
            answer="The venue closes at nine.",
            status=StatusType.SUCCESS,
            has_suggestion=True,
            todo=SuggestionTodo(
                text="Move the dinner",
                outcome="open",
                note=None,
                due_on=date(2026, 12, 31),
                completion="work",
            ),
            interaction_contract=contract,
        ),
        prompt_name="suggestion",
        prompt_version="test",
    )
    assert saved.error is None
    monkeypatch.setattr(deps, "is_mock_mode", lambda: False)
    monkeypatch.setattr(
        suggestion_job_timing, "SUGGESTION_JOB_POLL_INTERVAL_SECONDS", 0.01
    )
    handler = WSOrchestrationHandler(
        websocket=MagicMock(
            client_state=WebSocketState.CONNECTED, send_json=AsyncMock()
        ),
        session_store=InMemorySessionStore(max_age_seconds=3600),
        session_id="sess-1",
        user_id=USER_ID,
    )
    handler._get_suggestion_repository = AsyncMock(return_value=repository)  # type: ignore[method-assign]
    handler._get_action_state_repository = AsyncMock(return_value=repository)  # type: ignore[method-assign]
    await handler._relay_suggestion_result(
        LiveSuggestionProcess(process_id="process-1", suggestion_id=SUGGESTION_ID)
    )
    return repository


def _delete() -> None:
    update_todo(
        user_id=USER_ID,
        todo_id=suggestion_todo_id(SUGGESTION_ID),
        step=lambda todo: core.delete_by_user(todo, now=DELETED_AT),
    )


async def _reaction(repository: LocalSuggestionRepository, tmp_path: Path) -> object:
    bootstrap = await OverlayBootstrapService(
        repository, db_path=tmp_path / "runtime.db"
    ).build_for_suggestion(user_id=USER_ID, suggestion_id=SUGGESTION_ID)
    return bootstrap.snapshot.reactionState


@pytest.mark.parametrize("contract", ["action_offer", "message_only"])
async def test_the_popup_shows_the_deletion_as_a_dismissal_until_the_todo_is_restored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    owner: None,
    contract: SuggestionInteractionContract,
) -> None:
    repository = await _shown(tmp_path, monkeypatch, contract)

    _delete()
    assert await _reaction(repository, tmp_path) == "rejected"

    update_todo(
        user_id=USER_ID,
        todo_id=suggestion_todo_id(SUGGESTION_ID),
        step=lambda todo: core.restore(todo, now=RESTORED_AT),
    )
    assert await _reaction(repository, tmp_path) is None


@pytest.mark.parametrize("contract", ["action_offer", "message_only"])
async def test_a_deleted_suggestion_can_be_replied_to_but_no_longer_accepted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    owner: None,
    contract: SuggestionInteractionContract,
) -> None:
    await _shown(tmp_path, monkeypatch, contract)
    _delete()

    accepted = await accept_suggestion(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        command_id="11111111-1111-4111-8111-111111111111",
        language="ja",
        supplement=None,
        supplement_project_refs=(),
        supplement_work_refs=(),
        images=(),
        files=(),
    )
    replied = submit_action_message(
        SubmitActionMessageCommand(
            user_id=USER_ID,
            target=NewActionTarget(reply_to_suggestion_id=SUGGESTION_ID),
            message=ActionUserMessageInput(
                message_id="message-1", content="Book it anyway.", language="ja"
            ),
        )
    )

    assert accepted == SuggestionAcceptanceRejected("not_allowed")
    assert isinstance(replied, StartedActionMessageResult)


async def test_a_deleted_message_only_suggestion_keeps_its_history_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owner: None
) -> None:
    await _shown(tmp_path, monkeypatch, "message_only")
    _delete()
    app = FastAPI()
    app.include_router(history_router.router)
    app.dependency_overrides[history_router.get_current_user_id_from_token] = lambda: (
        USER_ID
    )

    with TestClient(app) as client:
        response = client.get(f"/api/agent/history/items/suggestion/{SUGGESTION_ID}")

    assert response.status_code == 200
    assert response.json()["status"] == "idle"


async def test_a_reply_after_the_deletion_keeps_the_dismissal_through_a_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owner: None
) -> None:
    repository = await _shown(tmp_path, monkeypatch, "action_offer")
    _delete()
    replied = submit_action_message(
        SubmitActionMessageCommand(
            user_id=USER_ID,
            target=NewActionTarget(reply_to_suggestion_id=SUGGESTION_ID),
            message=ActionUserMessageInput(
                message_id="message-1", content="Book it anyway.", language="ja"
            ),
        )
    )
    assert isinstance(replied, StartedActionMessageResult)
    update_todo(
        user_id=USER_ID,
        todo_id=suggestion_todo_id(SUGGESTION_ID),
        step=lambda todo: core.restore(todo, now=RESTORED_AT),
    )

    accepted = await accept_suggestion(
        user_id=USER_ID,
        suggestion_id=SUGGESTION_ID,
        command_id="11111111-1111-4111-8111-111111111111",
        language="ja",
        supplement=None,
        supplement_project_refs=(),
        supplement_work_refs=(),
        images=(),
        files=(),
    )

    assert accepted == SuggestionAcceptanceRejected("not_allowed")
    assert await _reaction(repository, tmp_path) == "rejected"
    with sqlite3.connect(tmp_path / "runtime.db") as connection:
        assert connection.execute("SELECT COUNT(*) FROM agent_actions").fetchone() == (
            1,
        )
        assert connection.execute(
            "SELECT COUNT(*) FROM jobs WHERE job_type = 'execute_action'"
        ).fetchone() == (1,)

"""The TODO list's HTTP boundary over a migrated store."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from tests.unit.local_runtime.migrated_db import prepare_test_database
from tests.unit.local_runtime.todos.store_support import (
    IMAGE,
    NOW,
    USER,
    T,
    execute,
    seed_action,
    stage_file,
)

from pantaray_agents.app.shared import install_common_exception_handlers
from pantaray_agents.auth_http import get_current_user_id_from_token
from pantaray_agents.local_runtime.runtime.identity import (
    register_logged_out_owner,
    reset_logged_out_owner,
)
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations
from pantaray_agents.local_runtime.todos import core, pickup
from pantaray_agents.local_runtime.todos.clock import (
    TodoClock,
)
from pantaray_agents.local_runtime.todos.conversation import todo_message_id
from pantaray_agents.local_runtime.todos.model import (
    ActionConversation,
    WrittenOrigin,
)
from pantaray_agents.local_runtime.todos.reads import read_todo
from pantaray_agents.local_runtime.todos.writes import (
    set_todo_check,
    update_todo,
)
from pantaray_agents.routers import todos as todos_router
from pantaray_agents.routers.local.registry import register_local_routers

TODOS = f"/v1/agents/users/{USER}/todos"
UNSTAGED_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
# Wednesday 2026-10-28 in Tokyo, the week before NOW's.
PREVIOUS_WEEK = replace(NOW, now="2026-10-28T03:00:00.000Z")
# Exactly 30 days after a deletion at NOW.
AFTER_RETENTION = replace(NOW, now="2026-12-04T03:00:00.000Z")


class _Clock:
    def __init__(self) -> None:
        self.current: TodoClock = NOW

    def __call__(self) -> TodoClock:
        return self.current


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "runtime.db"
    prepare_test_database(
        db_path=path, busy_timeout_ms=1_000, migrations=load_default_migrations()
    )
    monkeypatch.setenv("LOCAL_DB_PATH", str(path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")
    monkeypatch.setenv("LOCAL_ARTIFACT_ROOT", str(tmp_path / "artifacts"))
    register_logged_out_owner(USER)
    execute(
        path,
        f"""
        INSERT INTO users(user_id, ui_language, created_at, updated_at)
          VALUES ('{USER}', 'ja', '{T}', '{T}');
        INSERT INTO workspace_projects(project_id, user_id, display_name, created_at,
          updated_at) VALUES ('project-1', '{USER}', 'One', '{T}', '{T}');
        """,
    )
    yield path
    reset_logged_out_owner()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fixed = _Clock()
    monkeypatch.setattr(todos_router, "read_todo_clock", fixed)
    return fixed


@pytest.fixture
def client(db: Path, clock: _Clock) -> Iterator[TestClient]:
    app = FastAPI()
    register_local_routers(app)
    install_common_exception_handlers(app)
    app.dependency_overrides[get_current_user_id_from_token] = lambda: USER
    with TestClient(app) as test_client:
        yield test_client


def _create(
    client: TestClient, client_todo_id: str = "c-1", **fields: object
) -> Response:
    body: dict[str, object] = {
        "client_todo_id": client_todo_id,
        "project_id": "project-1",
        "organization_id": None,
        "text": "Send the quote",
        "due": None,
        **fields,
    }
    return client.post(TODOS, json=body)


def _created_id(
    client: TestClient, client_todo_id: str = "c-1", **fields: object
) -> str:
    response = _create(client, client_todo_id, **fields)
    assert response.status_code == 200, response.text
    return str(response.json()["todo_id"])


def _error_code(response: Response) -> str:
    return str(response.json()["detail"]["error_code"])


def _list(client: TestClient, **params: str) -> Any:  # the JSON body
    response = client.get(TODOS, params={"scope": "all", "project": "any", **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_another_users_path_is_forbidden(client: TestClient) -> None:
    other = "/v1/agents/users/someone-else/todos"

    assert client.get(f"{other}?scope=all&project=any").status_code == 403
    assert client.delete(f"{other}/any-todo").status_code == 403


def test_a_replayed_create_returns_the_same_todo_and_a_changed_one_conflicts(
    client: TestClient,
) -> None:
    first = _create(client)
    replayed = _create(client)
    conflicting = _create(client, text="Send the invoice")

    assert first.status_code == replayed.status_code == 200
    assert replayed.json() == first.json()
    assert first.json()["author"] == "user"
    # No start date given: it starts today.
    assert first.json()["starts_on"] == "2026-11-04"
    assert conflicting.status_code == 409
    assert _error_code(conflicting) == "TODO_CLIENT_ID_CONFLICT"
    assert len(_list(client)["items"]) == 1


@pytest.mark.parametrize(
    ("fields", "status_code", "error_code"),
    [
        ({"project_id": "missing"}, 404, "PROJECT_NOT_FOUND"),
        (
            {"project_id": None, "organization_id": "missing"},
            404,
            "ORGANIZATION_NOT_FOUND",
        ),
        ({"text": "two\nlines"}, 422, "TODO_INVALID_TEXT"),
        ({"text": "   "}, 422, "TODO_INVALID_TEXT"),
        (
            {
                "files": [
                    {"attachment_id": UNSTAGED_ID, "name": "a.txt", "byte_size": 5}
                ]
            },
            422,
            "TODO_ATTACHMENT_UNAVAILABLE",
        ),
    ],
)
def test_a_create_the_store_refuses_names_why(
    client: TestClient, fields: dict[str, object], status_code: int, error_code: str
) -> None:
    response = _create(client, **fields)

    assert response.status_code == status_code
    assert _error_code(response) == error_code


def test_a_todo_takes_the_files_and_images_the_composer_sends(
    client: TestClient, tmp_path: Path
) -> None:
    file = stage_file(tmp_path / "artifacts")

    response = _create(client, files=[file.model_dump()], images=[IMAGE.model_dump()])

    assert response.status_code == 200, response.text
    entry = read_todo(user_id=USER, todo_id=response.json()["todo_id"])
    assert entry is not None
    assert entry.todo.origin == WrittenOrigin(files=(file,), images=(IMAGE,))


def test_a_repeat_without_a_date_two_places_or_an_unknown_scope_is_an_input_error(
    client: TestClient,
) -> None:
    assert _create(client, due={"repeat": "weekly"}).status_code == 422
    # A project's TODO is in the project's organization, never in another.
    assert _create(client, organization_id="org-a").status_code == 422
    todo_id = _created_id(client)
    both = {"project_id": "project-1", "organization_id": "org-a"}
    assert client.put(f"{TODOS}/{todo_id}/place", json=both).status_code == 422
    for params in (
        {"scope": "organization", "project": "any"},
        {"scope": "all", "project": "any", "organization_id": "org-a"},
        {"scope": "all", "project": "project"},
    ):
        assert client.get(TODOS, params=params).status_code == 422


def test_a_todo_moves_between_the_users_places_and_refuses_one_not_theirs(
    client: TestClient, db: Path
) -> None:
    execute(
        db,
        f"""
        INSERT INTO workspace_organizations(organization_id, user_id, display_name,
          created_at, updated_at) VALUES ('org-1', '{USER}', 'Org', '{T}', '{T}');
        INSERT INTO users(user_id, ui_language, created_at, updated_at)
          VALUES ('someone-else', 'ja', '{T}', '{T}');
        INSERT INTO workspace_projects(project_id, user_id, display_name, created_at,
          updated_at) VALUES ('their-project', 'someone-else', 'Theirs', '{T}', '{T}');
        """,
    )
    todo_id = _created_id(client)

    def place(project_id: str | None, organization_id: str | None) -> Response:
        body = {"project_id": project_id, "organization_id": organization_id}
        return client.put(f"{TODOS}/{todo_id}/place", json=body)

    def listed_in_org_1() -> list[str]:
        query = {"scope": "organization", "organization_id": "org-1"}
        return [item["todo_id"] for item in _list(client, **query)["items"]]

    to_org = place(None, "org-1")
    assert to_org.status_code == 200, to_org.text
    assert (to_org.json()["project_id"], to_org.json()["organization_id"]) == (
        None,
        "org-1",
    )
    assert listed_in_org_1() == [todo_id]

    for refused, error_code in (
        (place("their-project", None), "PROJECT_NOT_FOUND"),
        (place(None, "missing"), "ORGANIZATION_NOT_FOUND"),
    ):
        assert (refused.status_code, _error_code(refused)) == (404, error_code)
    assert listed_in_org_1() == [todo_id]

    neither = place(None, None)
    assert (neither.json()["project_id"], neither.json()["organization_id"]) == (
        None,
        None,
    )
    assert place("project-1", None).json()["project_id"] == "project-1"
    missing = client.put(
        f"{TODOS}/no-such-todo/place",
        json={"project_id": None, "organization_id": None},
    )
    assert (missing.status_code, _error_code(missing)) == (404, "TODO_NOT_FOUND")


def test_the_user_removes_the_ais_check_and_checking_a_weekly_todo_adds_the_next(
    client: TestClient,
) -> None:
    todo_id = _created_id(client, due={"date": "2026-11-06", "repeat": "weekly"})
    checked = set_todo_check(
        user_id=USER, todo_id=todo_id, by="ai", checked=True, clock=NOW
    )
    assert isinstance(checked, core.CheckSet)

    unchecked = client.put(f"{TODOS}/{todo_id}/check", json={"checked": False})
    rechecked = client.put(f"{TODOS}/{todo_id}/check", json={"checked": True})

    assert unchecked.status_code == 200
    assert unchecked.json()["todo"]["state"] == {
        "kind": "not_started",
        "reason": "starting",
    }
    assert rechecked.json()["todo"]["state"]["by"] == "user"
    next_todo = rechecked.json()["next_todo"]
    assert next_todo["origin"] == {"kind": "recurrence"}
    assert next_todo["starts_on"] == "2026-11-11"
    assert next_todo["due"] == {"date": "2026-11-13", "repeat": "weekly"}


def test_the_list_sorts_by_due_and_a_todo_moved_to_tomorrow_waits_for_it(
    client: TestClient, clock: _Clock
) -> None:
    later = _created_id(client, "c-1", due={"date": "2026-11-20", "repeat": "none"})
    clock.current = replace(NOW, now="2026-11-04T03:00:01.000Z")
    sooner = _created_id(client, "c-2", due={"date": "2026-11-06", "repeat": "none"})

    moved = client.put(f"{TODOS}/{later}/start", json={"starts_on": "2026-11-05"})

    assert moved.status_code == 200, moved.text
    assert moved.json()["starts_on"] == "2026-11-05"
    assert moved.json()["state"] == {"kind": "not_started", "reason": "scheduled"}

    def listed(**params: str) -> list[str]:
        query = {"scope": "all", "project": "project", "project_id": "project-1"}
        response = client.get(TODOS, params={**query, **params})
        assert response.status_code == 200, response.text
        assert response.json()["today"] == "2026-11-04"
        return [item["todo_id"] for item in response.json()["items"]]

    assert listed() == [later, sooner]
    assert listed(sort="due") == [sooner, later]
    unknown = {"scope": "all", "project": "any", "sort": "name"}
    assert client.get(TODOS, params=unknown).status_code == 422


def test_a_todo_created_with_no_start_waits_until_the_user_sets_one(
    client: TestClient,
) -> None:
    created = _create(client, starts_on=None)
    todo_id = created.json()["todo_id"]

    assert created.status_code == 200, created.text
    assert created.json()["starts_on"] is None
    assert created.json()["state"] == {"kind": "not_started", "reason": "unscheduled"}
    assert _create(client, starts_on=None).json() == created.json()

    today = client.put(f"{TODOS}/{todo_id}/start", json={"starts_on": "2026-11-04"})
    unset = client.put(f"{TODOS}/{todo_id}/start", json={"starts_on": None})

    assert today.json()["state"] == {"kind": "not_started", "reason": "starting"}
    assert unset.status_code == 200, unset.text
    assert unset.json()["starts_on"] is None
    assert unset.json()["state"] == {"kind": "not_started", "reason": "unscheduled"}
    assert client.put(f"{TODOS}/{todo_id}/start", json={}).status_code == 422


def test_a_deleted_todo_refuses_check_and_due_but_deleting_again_is_fine(
    client: TestClient,
) -> None:
    todo_id = _created_id(client)

    first = client.delete(f"{TODOS}/{todo_id}")
    again = client.delete(f"{TODOS}/{todo_id}")
    check = client.put(f"{TODOS}/{todo_id}/check", json={"checked": True})
    due = client.put(f"{TODOS}/{todo_id}/due", json={"due": None})
    start = client.put(f"{TODOS}/{todo_id}/start", json={"starts_on": "2026-11-05"})
    place = client.put(
        f"{TODOS}/{todo_id}/place", json={"project_id": None, "organization_id": None}
    )

    assert first.status_code == again.status_code == 200
    assert again.json() == first.json()
    assert (check.status_code, _error_code(check)) == (409, "TODO_DELETED")
    assert (due.status_code, _error_code(due)) == (409, "TODO_DELETED")
    assert (start.status_code, _error_code(start)) == (409, "TODO_DELETED")
    assert (place.status_code, _error_code(place)) == (409, "TODO_DELETED")
    missing = client.delete(f"{TODOS}/no-such-todo")
    assert (missing.status_code, _error_code(missing)) == (404, "TODO_NOT_FOUND")


@pytest.mark.parametrize("run", ["running", "paused"])
def test_a_todo_whose_conversation_runs_or_waits_cannot_be_deleted(
    client: TestClient, db: Path, run: str
) -> None:
    todo_id = _created_id(client)
    seed_action(
        db, "a", message_id=todo_message_id(todo_id), status="processing", run=run
    )

    busy = client.delete(f"{TODOS}/{todo_id}")

    assert (busy.status_code, _error_code(busy)) == (409, "TODO_BUSY")
    execute(db, "UPDATE agent_actions SET status = 'success'")
    deleted = client.delete(f"{TODOS}/{todo_id}")
    assert deleted.status_code == 200
    assert deleted.json()["conversation"] == {
        "kind": "action",
        "action_id": "a",
        "latest_completion_event_id": None,
    }


def test_approving_the_ais_deletion_request_waits_for_the_run_and_answers_once(
    client: TestClient, db: Path
) -> None:
    todo_id = _created_id(client)
    update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.request_deletion(
            todo, request_id="r-1", reason="Duplicate", now=NOW.now
        ),
    )
    seed_action(
        db, "a", message_id=todo_message_id(todo_id), status="processing", run="running"
    )
    answer = f"{TODOS}/{todo_id}/deletion-requests/r-1/answer"

    assert _list(client)["items"][0]["deletion_request"] == {
        "request_id": "r-1",
        "reason": "Duplicate",
    }
    busy = client.post(answer, json={"answer": "approve"})
    kept = client.post(answer, json={"answer": "keep"})
    stale = client.post(answer, json={"answer": "approve"})

    assert (busy.status_code, _error_code(busy)) == (409, "TODO_BUSY")
    assert kept.status_code == 200
    assert kept.json()["deletion_request"] is None
    assert (stale.status_code, _error_code(stale)) == (409, "TODO_REQUEST_STALE")


def test_a_deleted_todo_is_listed_and_restorable_until_retention_ends(
    client: TestClient, clock: _Clock
) -> None:
    kept_id = _created_id(client, "c-kept")
    expired_id = _created_id(client, "c-expired")
    client.delete(f"{TODOS}/{kept_id}")
    client.delete(f"{TODOS}/{expired_id}")

    listed = client.get(f"{TODOS}/deleted", params={"scope": "all"})
    restored = client.post(f"{TODOS}/{kept_id}/restore")
    restored_again = client.post(f"{TODOS}/{kept_id}/restore")
    clock.current = AFTER_RETENTION
    expired = client.post(f"{TODOS}/{expired_id}/restore")

    assert listed.status_code == 200
    assert listed.json()[0] == {
        "todo_id": listed.json()[0]["todo_id"],
        "project_id": "project-1",
        "text": "Send the quote",
        "deleted_by": "user",
        "deleted_at": NOW.now,
        "purge_on": "2026-12-04",
    }
    assert restored.status_code == restored_again.status_code == 200
    assert restored_again.json() == restored.json()
    assert (expired.status_code, _error_code(expired)) == (
        409,
        "TODO_RESTORE_EXPIRED",
    )
    assert client.get(f"{TODOS}/deleted", params={"scope": "all"}).json() == []


def test_the_list_shows_each_todo_with_its_state_and_conversation(
    client: TestClient, db: Path, clock: _Clock
) -> None:
    clock.current = PREVIOUS_WEEK
    old_id = _created_id(client, "c-old", starts_on="2026-10-28")
    clock.current = NOW
    working_id = _created_id(client, "c-now")
    seed_action(
        db,
        "a",
        message_id=todo_message_id(working_id),
        status="processing",
        run="running",
    )

    page = _list(client)

    assert page["today"] == "2026-11-04"
    assert [
        (item["todo_id"], item["state"], item["conversation"]) for item in page["items"]
    ] == [
        (
            old_id,
            {"kind": "not_started", "reason": "starting"},
            {"kind": "none"},
        ),
        (
            working_id,
            {"kind": "working", "note": None},
            {"kind": "action", "action_id": "a", "latest_completion_event_id": None},
        ),
    ]
    assert page["items"][0]["starts_on"] == "2026-10-28"


@pytest.mark.parametrize(
    ("status", "run"), [("success", "completed"), ("error", "failed")]
)
def test_a_run_that_answered_or_failed_names_its_end_for_the_unread_mark(
    client: TestClient, db: Path, status: str, run: str
) -> None:
    todo_id = _created_id(client)
    seed_action(db, "a", message_id=todo_message_id(todo_id), status=status, run=run)

    (item,) = _list(client)["items"]

    assert item["conversation"] == {
        "kind": "action",
        "action_id": "a",
        "latest_completion_event_id": "end-a",
    }


def _started(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """A TODO the pickup started, its run still queued; and its conversation."""

    monkeypatch.setattr(pickup, "read_todo_clock", lambda: NOW)
    todo_id = _created_id(client)
    pickup.pick_up_todos(user_id=USER)
    entry = read_todo(user_id=USER, todo_id=todo_id)
    assert entry is not None and isinstance(entry.conversation, ActionConversation)
    return todo_id, entry.conversation.action_id


# Catches the request of a TODO the list no longer shows (checked over 7 days ago)
# missing from its Action's conversation, or one shown for another Action.
def test_an_actions_todo_deletion_request_is_read_by_the_action_even_off_the_list(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    todo_id, action_id = _started(client, monkeypatch)
    request_url = f"{TODOS}/actions/{action_id}/deletion-request"
    assert client.get(request_url).json() is None

    checked = set_todo_check(
        user_id=USER,
        todo_id=todo_id,
        by="user",
        checked=True,
        clock=replace(NOW, now="2026-10-20T03:00:00.000Z"),
    )
    assert isinstance(checked, core.CheckSet)
    update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.request_deletion(
            todo, request_id="r-1", reason="Takahashi handles it now.", now=NOW.now
        ),
    )

    assert _list(client)["items"] == []
    response = client.get(request_url)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "request_id": "r-1",
        "reason": "Takahashi handles it now.",
        "todo_id": todo_id,
    }
    assert client.get(f"{TODOS}/actions/other/deletion-request").json() is None
    client.post(
        f"{TODOS}/{todo_id}/deletion-requests/r-1/answer", json={"answer": "keep"}
    )
    assert client.get(request_url).json() is None


def _action_status(db: Path, action_id: str) -> str:
    with closing(sqlite3.connect(db)) as connection:
        (status,) = connection.execute(
            "SELECT status FROM agent_actions WHERE action_id = ?", (action_id,)
        ).fetchone()
    return str(status)


def _terminal_event_id(db: Path, action_id: str) -> str | None:
    with closing(sqlite3.connect(db)) as connection:
        (event_id,) = connection.execute(
            "SELECT terminal_event_id FROM processes"
            " WHERE action_id = ? AND kind = 'action'",
            (action_id,),
        ).fetchone()
    return None if event_id is None else str(event_id)


def test_moving_a_started_todos_start_past_today_stops_its_run_until_then(
    client: TestClient, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Catches a start that moves while the run goes on, and a run stopped by a
    # move to today, which only changes the date.
    todo_id, action_id = _started(client, monkeypatch)

    today = client.put(f"{TODOS}/{todo_id}/start", json={"starts_on": "2026-11-03"})

    assert today.status_code == 200, today.text
    assert today.json()["state"] == {"kind": "working", "note": None}
    assert _action_status(db, action_id) == "queued"

    later = client.put(f"{TODOS}/{todo_id}/start", json={"starts_on": "2026-11-06"})

    assert later.status_code == 200, later.text
    assert later.json()["starts_on"] == "2026-11-06"
    assert later.json()["state"] == {"kind": "not_started", "reason": "scheduled"}
    # The run ended with an event, but the user's own move stopped it: nothing
    # new to see, so the row does not turn unread.
    assert _terminal_event_id(db, action_id) is not None
    assert later.json()["conversation"] == {
        "kind": "action",
        "action_id": action_id,
        "latest_completion_event_id": None,
    }
    assert _action_status(db, action_id) == "canceled"


def test_a_done_todos_start_moves_without_putting_anything_back(
    client: TestClient, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    todo_id, action_id = _started(client, monkeypatch)
    set_todo_check(user_id=USER, todo_id=todo_id, by="ai", checked=True, clock=NOW)

    moved = client.put(f"{TODOS}/{todo_id}/start", json={"starts_on": "2026-11-06"})

    assert moved.status_code == 200, moved.text
    assert moved.json()["state"]["kind"] == "done"
    assert _action_status(db, action_id) == "queued"

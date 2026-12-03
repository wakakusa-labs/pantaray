"""A suggestion's rating over HTTP, on a migrated store."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.unit.local_runtime.migrated_db import prepare_test_database
from tests.unit.local_runtime.todos.store_support import NOW, USER, T, execute

from pantaray_agents.app.shared import install_common_exception_handlers
from pantaray_agents.auth_http import get_current_user_id_from_token
from pantaray_agents.local_runtime.runtime.identity import (
    register_logged_out_owner,
    reset_logged_out_owner,
)
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations
from pantaray_agents.local_runtime.todos import core
from pantaray_agents.local_runtime.todos.writes import suggestion_todo_id, update_todo
from pantaray_agents.routers import suggestion as suggestion_router
from pantaray_agents.routers.local.registry import register_local_routers

RATING = f"/v1/agents/users/{USER}/suggestions/s-1/rating"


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
        INSERT INTO agent_suggestions(suggestion_id, user_id, status, answer,
          prompt_name, prompt_version, has_suggestion, interaction_contract,
          created_at, updated_at)
          VALUES ('s-1', '{USER}', 'success', 'Shall I draft the notes?',
                  'suggestion', '1', 1, 'action_offer', '{T}', '{T}'),
                 ('s-empty', '{USER}', 'success', '', 'suggestion', '1', 0,
                  NULL, '{T}', '{T}');
        INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
          suggestion_id, starts_on, created_at)
          VALUES ('{suggestion_todo_id("s-1")}', '{USER}', 'Draft the notes', 'ai',
                  'suggestion', 's-1', '2026-11-04', '{T}');
        """,
    )
    yield path
    reset_logged_out_owner()


@pytest.fixture
def checks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []
    monkeypatch.setattr(
        suggestion_router,
        "request_todo_check_on_good",
        lambda *, user_id, suggestion_id: asked.append(suggestion_id),
    )
    return asked


@pytest.fixture
def client(db: Path, checks: list[str]) -> Iterator[TestClient]:
    app = FastAPI()
    register_local_routers(app)
    install_common_exception_handlers(app)
    app.dependency_overrides[get_current_user_id_from_token] = lambda: USER
    with TestClient(app) as test_client:
        yield test_client


def _rated_events(db: Path) -> int:
    with closing(sqlite3.connect(db)) as connection:
        row = connection.execute(
            "SELECT COUNT(*) FROM hook_inbox WHERE event_name = 'suggestion.rated'"
        ).fetchone()
    return int(row[0])


def test_good_asks_for_the_completion_check_once_and_a_resend_records_nothing(
    client: TestClient, db: Path, checks: list[str]
) -> None:
    first = client.put(RATING, json={"rating": "good"})
    again = client.put(RATING, json={"rating": "good"})

    assert first.status_code == again.status_code == 200
    assert first.json() == {
        "rating": "good",
        "reason": None,
        "deletable_todo_id": suggestion_todo_id("s-1"),
    }
    assert checks == ["s-1"]
    assert _rated_events(db) == 1


def test_bad_and_taking_a_rating_back_ask_for_no_check(
    client: TestClient, checks: list[str]
) -> None:
    client.put(RATING, json={"rating": "bad"})
    client.put(RATING, json={"rating": "bad", "reason": "Already done."})
    taken_back = client.put(RATING, json={"rating": None})

    assert taken_back.json()["rating"] is None
    assert client.get(RATING).json()["rating"] is None
    assert checks == []


def test_a_reason_stays_with_bad_and_goes_when_the_rating_turns_good(
    client: TestClient, checks: list[str]
) -> None:
    bad = client.put(RATING, json={"rating": "bad", "reason": "  Not mine.  "})
    good = client.put(RATING, json={"rating": "good"})

    assert bad.json()["reason"] == "Not mine."
    assert good.json() == {
        "rating": "good",
        "reason": None,
        "deletable_todo_id": suggestion_todo_id("s-1"),
    }
    assert checks == ["s-1"]


@pytest.mark.parametrize(
    "body",
    [
        {"rating": "good", "reason": "Useful."},
        {"rating": None, "reason": "Useful."},
        {"rating": "great"},
    ],
)
def test_a_reason_without_bad_or_an_unknown_rating_is_refused(
    client: TestClient, db: Path, body: dict[str, object]
) -> None:
    assert client.put(RATING, json=body).status_code == 422
    assert client.get(RATING).json()["rating"] is None
    assert _rated_events(db) == 0


def test_a_run_that_suggested_nothing_or_another_id_cannot_be_rated(
    client: TestClient,
) -> None:
    empty = f"/v1/agents/users/{USER}/suggestions/s-empty/rating"
    unknown = f"/v1/agents/users/{USER}/suggestions/s-unknown/rating"

    assert client.put(empty, json={"rating": "good"}).status_code == 404
    assert client.get(unknown).status_code == 404


def test_a_deleted_todo_is_no_longer_offered_for_deletion(
    client: TestClient,
) -> None:
    update_todo(
        user_id=USER,
        todo_id=suggestion_todo_id("s-1"),
        step=lambda todo: core.delete_by_user(todo, now=NOW.now),
    )

    assert client.get(RATING).json()["deletable_todo_id"] is None


def test_another_users_path_is_forbidden(client: TestClient) -> None:
    other = "/v1/agents/users/someone-else/suggestions/s-1/rating"

    assert client.put(other, json={"rating": "good"}).status_code == 403
    assert client.get(other).status_code == 403

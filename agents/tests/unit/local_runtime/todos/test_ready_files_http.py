"""A reviewed file changes ownership lifecycle only by explicit user adoption."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pantaray_agents.auth_http import get_current_user_id_from_token
from pantaray_agents.local_runtime.todos import core, ready_files
from pantaray_agents.local_runtime.todos.db import todo_db_connection
from pantaray_agents.local_runtime.todos.retention import purge_expired_todos
from pantaray_agents.local_runtime.todos.writes import update_todo
from pantaray_agents.routers import ready_suggestions

from .store_support import USER, count

_OTHER_OWNER = "another-user"
_ROOT = f"/v1/agents/users/{USER}"
_READY = f"{_ROOT}/ready/suggestions"
_NOW = "2026-12-11T00:00:00.000Z"
_EXPIRES = "2026-12-13T00:00:00.000Z"
_CONTENT = "確定した文面".encode()


@pytest.fixture
def client(db: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(ready_files, "now_utc_iso", lambda: _NOW)
    app = FastAPI()
    app.include_router(ready_suggestions.router)
    app.dependency_overrides[get_current_user_id_from_token] = lambda: USER
    with TestClient(app, raise_server_exceptions=False) as session:
        yield session


def _seed(suggestion_id: str, *, expires: str = _EXPIRES, owner: str = USER) -> str:
    with todo_db_connection() as connection, connection:
        connection.execute(
            """
            INSERT INTO users (user_id, ui_language, created_at, updated_at) VALUES (?, 'en', ?, ?)
            ON CONFLICT(user_id) DO NOTHING
            """,
            (owner, _NOW, _NOW),
        )
        connection.execute(
            """
            INSERT INTO agent_suggestions (
                suggestion_id, user_id, status, created_at, updated_at
            ) VALUES (?, ?, 'success', ?, ?)
            """,
            (suggestion_id, owner, _NOW, _NOW),
        )
        connection.execute(
            """
            INSERT INTO verified_suggestion_files (
                suggestion_id, filename, content, content_sha256, verified_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                suggestion_id,
                "返信案.md",
                _CONTENT,
                hashlib.sha256(_CONTENT).hexdigest(),
                _NOW,
                expires,
            ),
        )
    return f"{_READY}/{suggestion_id}"


def test_concurrent_adoption_preserves_reviewed_bytes_under_the_todo(
    db: Path, client: TestClient
) -> None:
    item = _seed("reviewed")
    assert client.get(f"{item}/file").content == _CONTENT
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, replay = [
            future.result()
            for future in (
                pool.submit(client.post, f"{item}/adopt"),
                pool.submit(client.post, f"{item}/adopt"),
            )
        ]
    assert first.status_code == replay.status_code == 200
    assert first.json() == replay.json()
    todo_id = first.json()["todo_id"]
    pinned = f"{_ROOT}/todos/{todo_id}/ready-file"
    assert count(db, "SELECT COUNT(*) FROM todo_items WHERE author='user'") == 1
    assert client.get(_READY).json() == {"items": []}
    assert client.get(f"{item}/file").status_code == 404
    assert client.delete(item).status_code == 204
    assert client.get(pinned).content == _CONTENT
    assert client.get(pinned.replace(USER, "another-user", 1)).status_code == 403
    with todo_db_connection() as connection, connection:
        connection.execute(
            "DELETE FROM agent_suggestions WHERE suggestion_id='reviewed'"
        )
    ready_files.purge_expired_ready_files(owner=USER, now=_EXPIRES)
    assert client.get(pinned).content == _CONTENT
    update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.delete_by_user(todo, now=_NOW),
    )
    assert client.get(pinned).status_code == 404
    update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.restore(todo, now=_EXPIRES),
    )
    assert client.get(pinned).content == _CONTENT
    update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.delete_by_user(todo, now=_NOW),
    )
    purge_expired_todos(user_id=USER, now="2027-01-11T00:00:00.000Z")
    assert client.get(pinned).status_code == 404
    assert count(db, "SELECT COUNT(*) FROM todo_ready_files") == 0


def test_adopted_file_head_shares_download_metadata_and_visibility(
    client: TestClient,
) -> None:
    item = _seed("reviewed-metadata")
    missing = client.head(f"{_ROOT}/todos/missing/ready-file")
    assert missing.status_code == 404
    todo_id = client.post(f"{item}/adopt").json()["todo_id"]
    path = f"{_ROOT}/todos/{todo_id}/ready-file"

    metadata = client.head(path)
    download = client.get(path)
    assert metadata.status_code == 200
    assert metadata.content == b""
    for header in (
        "content-disposition",
        "content-length",
        "content-type",
        "cache-control",
    ):
        assert metadata.headers[header] == download.headers[header]
    assert client.head(path.replace(USER, _OTHER_OWNER, 1)).status_code == 403

    update_todo(
        user_id=USER,
        todo_id=todo_id,
        step=lambda todo: core.delete_by_user(todo, now=_NOW),
    )
    assert client.head(path).status_code == 404


def test_discard_and_expiry_cannot_create_a_todo(db: Path, client: TestClient) -> None:
    discarded = _seed("discarded")
    expired = _seed("expired", expires=_NOW)
    valid = _seed("valid")
    foreign = _seed("foreign", owner=_OTHER_OWNER)
    _seed("foreign-expired", owner=_OTHER_OWNER, expires=_NOW)
    assert client.get(f"{foreign}/file").status_code == 404
    assert client.post(f"{foreign}/adopt").status_code == 404
    assert client.delete(foreign).status_code == 204
    assert len(client.get(_READY).json()["items"]) == 2
    assert client.delete(discarded.replace(USER, "another-user", 1)).status_code == 403
    assert client.get(f"{discarded}/file").content == _CONTENT
    assert client.delete(discarded).status_code == 204
    for item in (discarded, expired):
        assert client.get(f"{item}/file").status_code == 404
        assert client.post(f"{item}/adopt").status_code == 404
    assert count(db, "SELECT COUNT(*) FROM todo_items") == 0
    ready_files.purge_expired_ready_files(owner=USER, now=_NOW)
    assert count(db, "SELECT COUNT(*) FROM verified_suggestion_files") == 3
    assert client.get(f"{valid}/file").content == _CONTENT


def test_a_failed_transfer_leaves_the_source_and_no_partial_todo(
    db: Path, client: TestClient
) -> None:
    item = _seed("blocked-transfer")
    with todo_db_connection() as connection, connection:
        connection.execute(
            """
            CREATE TRIGGER reject_pin BEFORE INSERT ON todo_ready_files
            BEGIN SELECT RAISE(ABORT, 'pin storage failed'); END
            """
        )
    assert client.post(f"{item}/adopt").status_code == 500
    assert count(db, "SELECT COUNT(*) FROM todo_items") == 0
    assert client.get(f"{item}/file").content == _CONTENT
    with todo_db_connection() as connection, connection:
        connection.execute("DROP TRIGGER reject_pin")
        connection.execute(
            "UPDATE verified_suggestion_files SET content = ?", (b"changed",)
        )
    assert client.get(f"{item}/file").status_code == 500
    assert client.post(f"{item}/adopt").status_code == 500
    assert count(db, "SELECT COUNT(*) FROM todo_items") == 0

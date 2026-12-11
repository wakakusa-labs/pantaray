"""Move the reviewed bytes from the temporary shelf to an explicitly created TODO."""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import PurePosixPath

from pantaray_agents.local_runtime.runtime.utc_timestamps import now_utc_iso
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.todos.core import Rejected, create_todo
from pantaray_agents.local_runtime.todos.db import todo_db_connection
from pantaray_agents.local_runtime.todos.model import TodoId, WrittenOrigin
from pantaray_agents.local_runtime.todos.writes import insert_todo, suggestion_todo_id


class ReadyFileUnavailableError(RuntimeError):
    """The stored artifact cannot be presented as a verified Ready file."""


@dataclass(frozen=True, slots=True)
class PendingReadyItem:
    suggestion_id: str
    filename: str
    expires_at: str


def read_pending_ready_items(*, owner: str) -> tuple[PendingReadyItem, ...]:
    with todo_db_connection() as connection:
        rows = connection.execute(
            """
            SELECT file.suggestion_id, file.filename, file.expires_at
            FROM verified_suggestion_files AS file
            JOIN agent_suggestions AS suggestion USING (suggestion_id)
            WHERE suggestion.user_id = ? AND file.expires_at > ?
            ORDER BY expires_at, suggestion_id
            """,
            (owner, now_utc_iso()),
        ).fetchall()
    return tuple(
        PendingReadyItem(row["suggestion_id"], row["filename"], row["expires_at"])
        for row in rows
    )


@dataclass(frozen=True, slots=True)
class ReadyFile:
    filename: str
    content: bytes
    sha256: str


def _checked_file(row: sqlite3.Row) -> ReadyFile:
    result = ReadyFile(row["filename"], row["content"], row["content_sha256"])
    if hashlib.sha256(result.content).hexdigest() != result.sha256:
        raise ReadyFileUnavailableError("Stored Ready file digest does not match")
    return result


def _pending_file(
    connection: sqlite3.Connection, *, owner: str, suggestion_id: str, now: str
) -> ReadyFile | None:
    row = connection.execute(
        """
        SELECT file.filename, file.content, file.content_sha256
        FROM verified_suggestion_files AS file
        JOIN agent_suggestions AS suggestion USING (suggestion_id)
        WHERE suggestion.user_id = ? AND file.suggestion_id = ? AND file.expires_at > ?
        """,
        (owner, suggestion_id, now),
    ).fetchone()
    return None if row is None else _checked_file(row)


def pending_ready_file(*, owner: str, suggestion_id: str) -> ReadyFile | None:
    with todo_db_connection() as connection:
        return _pending_file(
            connection, owner=owner, suggestion_id=suggestion_id, now=now_utc_iso()
        )


def _delete_pending(
    connection: sqlite3.Connection, *, owner: str, suggestion_id: str
) -> None:
    connection.execute(
        """
        DELETE FROM verified_suggestion_files WHERE suggestion_id IN (
            SELECT suggestion_id FROM agent_suggestions WHERE suggestion_id = ? AND user_id = ?
        )
        """,
        (suggestion_id, owner),
    )


def discard_pending_ready_file(*, owner: str, suggestion_id: str) -> None:
    with todo_db_connection() as connection, immediate_transaction(connection):
        _delete_pending(connection, owner=owner, suggestion_id=suggestion_id)


def adopt_ready_file(*, owner: str, suggestion_id: str) -> TodoId | None:
    todo_id = suggestion_todo_id(suggestion_id)
    with todo_db_connection() as connection, immediate_transaction(connection):
        existing = connection.execute(
            """
            SELECT todo.deleted_at
            FROM todo_ready_files AS file JOIN todo_items AS todo USING (todo_id)
            WHERE todo.todo_id = ? AND todo.user_id = ?
            """,
            (todo_id, owner),
        ).fetchone()
        if existing is not None:
            return todo_id if existing["deleted_at"] is None else None
        now = now_utc_iso()
        carried = _pending_file(
            connection, owner=owner, suggestion_id=suggestion_id, now=now
        )
        if carried is None:
            return None
        todo = create_todo(
            todo_id=todo_id,
            text=" ".join(PurePosixPath(carried.filename).stem.split()),
            author="user",
            origin=WrittenOrigin(),
            project_id=None,
            organization_id=None,
            starts_on=None,
            due=None,
            now=now,
        )
        if isinstance(todo, Rejected):
            raise ReadyFileUnavailableError("Stored Ready filename cannot title a TODO")
        insert_todo(connection, user_id=owner, todo=todo, client_todo_id=None)
        connection.execute(
            """
            INSERT INTO todo_ready_files (todo_id, filename, content, content_sha256)
            VALUES (?, ?, ?, ?)
            """,
            (todo_id, carried.filename, carried.content, carried.sha256),
        )
        _delete_pending(connection, owner=owner, suggestion_id=suggestion_id)
        return todo_id


def adopted_ready_file(*, owner: str, todo_id: TodoId) -> ReadyFile | None:
    with todo_db_connection() as connection:
        row = connection.execute(
            """
            SELECT file.filename, file.content, file.content_sha256
            FROM todo_ready_files AS file JOIN todo_items AS todo USING (todo_id)
            WHERE todo.todo_id = ? AND todo.user_id = ? AND todo.deleted_at IS NULL
            """,
            (todo_id, owner),
        ).fetchone()
    return None if row is None else _checked_file(row)


def purge_expired_ready_files(*, owner: str, now: str) -> None:
    with todo_db_connection() as connection, immediate_transaction(connection):
        connection.execute(
            """
            DELETE FROM verified_suggestion_files WHERE expires_at <= ? AND suggestion_id IN (
                SELECT suggestion_id FROM agent_suggestions WHERE user_id = ?
            )
            """,
            (now, owner),
        )

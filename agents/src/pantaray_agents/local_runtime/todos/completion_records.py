"""`todo_auto_completions` rows, read and written in the caller's transaction."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence

from pantaray_agents.local_runtime.todos.model import AutoCompletion, TodoId


def read_auto_completions(
    connection: sqlite3.Connection, *, user_id: str, todo_ids: Sequence[TodoId]
) -> dict[TodoId, tuple[AutoCompletion, ...]]:
    """Each TODO's completions, oldest first; a TODO with none maps to ()."""

    if not todo_ids:
        return {}
    completions: dict[TodoId, list[AutoCompletion]] = {
        todo_id: [] for todo_id in todo_ids
    }
    rows = connection.execute(
        "SELECT todo_id, completion_id, run_id, reason, quotes_json, created_at, "
        "undone_at FROM todo_auto_completions WHERE user_id = ? AND todo_id IN "
        "(SELECT value FROM json_each(?)) ORDER BY created_at, completion_id",
        (user_id, json.dumps(list(todo_ids))),
    ).fetchall()
    for row in rows:
        completions[str(row[0])].append(
            AutoCompletion(
                completion_id=str(row[1]),
                run_id=str(row[2]),
                reason=str(row[3]),
                quotes=tuple(json.loads(row[4])),
                created_at=str(row[5]),
                undone_at=None if row[6] is None else str(row[6]),
            )
        )
    return {todo_id: tuple(found) for todo_id, found in completions.items()}


def insert_auto_completion(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    todo_id: TodoId,
    completion: AutoCompletion,
) -> None:
    connection.execute(
        "INSERT INTO todo_auto_completions(completion_id, user_id, todo_id, run_id, "
        "reason, quotes_json, created_at, undone_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            completion.completion_id,
            user_id,
            todo_id,
            completion.run_id,
            completion.reason,
            json.dumps(list(completion.quotes), ensure_ascii=False),
            completion.created_at,
            completion.undone_at,
        ),
    )


def mark_auto_completions_undone(
    connection: sqlite3.Connection, *, user_id: str, todo_id: TodoId, now: str
) -> None:
    """The TODO's check was taken back: its standing completion is undone."""

    connection.execute(
        "UPDATE todo_auto_completions SET undone_at = ? "
        "WHERE user_id = ? AND todo_id = ? AND undone_at IS NULL",
        (now, user_id, todo_id),
    )

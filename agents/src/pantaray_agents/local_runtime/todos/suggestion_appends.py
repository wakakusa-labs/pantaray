"""Suggestions added to a TODO whose work they continue (`todo_suggestion_appends`).

Such a Suggestion is a message in the TODO's conversation, not a TODO of its
own: adding it never changes the TODO's row, and the next USER message of
the TODO's conversation carries it to the TODO's Action. Read and written in the caller's
transaction.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from pantaray_agents.local_runtime.hooks.events import TodoSaved
from pantaray_agents.local_runtime.hooks.inbox import record_event
from pantaray_agents.local_runtime.todos.model import AppendedSuggestion, TodoId
from pantaray_agents.schema.agent.suggestion import SUGGESTION_ARTIFACTS_ADAPTER


class TodoNotOpenError(Exception):
    """The TODO a Suggestion continues was checked or deleted during its run, so
    the Suggestion is not shown, as when its own TODO is refused."""


def append_suggestion_to_todo(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    todo_id: TodoId,
    suggestion_id: str,
    notify: bool,
    now: str,
) -> None:
    """Add the Suggestion to the TODO, which must still be open: neither
    checked nor deleted.

    The TODO list reads its TODOs again, as after any save, so the row shows
    what was added.

    Raises:
        TodoNotOpenError: the TODO is not open, or not the user's.
    """

    added = connection.execute(
        "INSERT INTO todo_suggestion_appends("
        "suggestion_id, user_id, todo_id, notify, created_at) "
        "SELECT ?, user_id, todo_id, ?, ? FROM todo_items "
        "WHERE user_id = ? AND todo_id = ? "
        "AND checked_at IS NULL AND deleted_at IS NULL",
        (suggestion_id, int(notify), now, user_id, todo_id),
    )
    if added.rowcount != 1:
        raise TodoNotOpenError(todo_id)
    record_event(connection, user_id=user_id, event=TodoSaved(), occurred_at=now)


def read_appended_suggestions(
    connection: sqlite3.Connection, *, user_id: str, todo_ids: Sequence[TodoId]
) -> dict[TodoId, tuple[AppendedSuggestion, ...]]:
    """Each TODO's added Suggestions, oldest first; a TODO with none maps to ()."""

    if not todo_ids:
        return {}
    appended: dict[TodoId, list[AppendedSuggestion]] = {
        todo_id: [] for todo_id in todo_ids
    }
    rows = connection.execute(
        "SELECT added.todo_id, added.suggestion_id, suggestion.answer, "
        "suggestion.artifacts_json, added.notify, added.created_at, "
        "added.handed_message_id "
        "FROM todo_suggestion_appends AS added JOIN agent_suggestions AS suggestion "
        "ON suggestion.suggestion_id = added.suggestion_id "
        "WHERE added.user_id = ? AND added.todo_id IN "
        "(SELECT value FROM json_each(?)) "
        "ORDER BY added.created_at, added.suggestion_id",
        (user_id, json.dumps(list(todo_ids))),
    ).fetchall()
    for row in rows:
        appended[str(row[0])].append(
            AppendedSuggestion(
                suggestion_id=str(row[1]),
                answer=str(row[2]),
                artifacts=tuple(SUGGESTION_ARTIFACTS_ADAPTER.validate_json(row[3])),
                notify=bool(row[4]),
                appended_at=str(row[5]),
                handed_message_id=None if row[6] is None else str(row[6]),
            )
        )
    return {todo_id: tuple(found) for todo_id, found in appended.items()}


def read_suggestion_append(
    connection: sqlite3.Connection, *, user_id: str, suggestion_id: str
) -> tuple[TodoId, bool] | None:
    """The TODO this Suggestion was added to and whether it notified; None for
    a Suggestion that was not added to one."""

    row = connection.execute(
        "SELECT todo_id, notify FROM todo_suggestion_appends "
        "WHERE user_id = ? AND suggestion_id = ?",
        (user_id, suggestion_id),
    ).fetchone()
    return None if row is None else (str(row[0]), bool(row[1]))


@dataclass(frozen=True, slots=True)
class HandedSuggestion:
    """A Suggestion added to the TODO, as the turn that takes it in reads it."""

    suggestion_id: str
    answer: str
    artifacts: tuple[str, ...]


def hand_appended_suggestions(
    connection: sqlite3.Connection, *, user_id: str, todo_id: TodoId, message_id: str
) -> tuple[HandedSuggestion, ...]:
    """The Suggestions added to the TODO that no earlier message of its
    conversation carried, oldest first, now carried by the USER message
    ``message_id`` in the caller's transaction."""

    connection.execute(
        "UPDATE todo_suggestion_appends SET handed_message_id = ? "
        "WHERE user_id = ? AND todo_id = ? AND handed_message_id IS NULL",
        (message_id, user_id, todo_id),
    )
    rows = connection.execute(
        "SELECT added.suggestion_id, suggestion.answer, suggestion.artifacts_json "
        "FROM todo_suggestion_appends AS added JOIN agent_suggestions AS suggestion "
        "ON suggestion.suggestion_id = added.suggestion_id "
        "WHERE added.user_id = ? AND added.handed_message_id = ? "
        "ORDER BY added.created_at, added.suggestion_id",
        (user_id, message_id),
    ).fetchall()
    return tuple(
        HandedSuggestion(
            suggestion_id=str(row[0]),
            answer=str(row[1]),
            artifacts=tuple(SUGGESTION_ARTIFACTS_ADAPTER.validate_json(row[2])),
        )
        for row in rows
    )


def release_appended_suggestions(
    connection: sqlite3.Connection, *, user_id: str, message_id: str
) -> None:
    """The USER message ``message_id`` was withdrawn before a run took it in:
    what it carried goes with the conversation's next message instead."""

    connection.execute(
        "UPDATE todo_suggestion_appends SET handed_message_id = NULL "
        "WHERE user_id = ? AND handed_message_id = ?",
        (user_id, message_id),
    )


__all__ = [
    "HandedSuggestion",
    "TodoNotOpenError",
    "hand_appended_suggestions",
    "append_suggestion_to_todo",
    "read_appended_suggestions",
    "read_suggestion_append",
    "release_appended_suggestions",
]

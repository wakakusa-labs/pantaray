"""Read stored TODOs, each list with the conversations that go with its TODOs."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from pantaray_agents.local_runtime.todos import core
from pantaray_agents.local_runtime.todos.clock import TodoClock
from pantaray_agents.local_runtime.todos.completion_records import (
    read_auto_completions,
)
from pantaray_agents.local_runtime.todos.conversation import (
    resolve_todo_conversations,
)
from pantaray_agents.local_runtime.todos.db import (
    TODO_SELECT,
    TodoProjectFilter,
    TodoScope,
    read_todo_row,
    todo_db_connection,
    todo_from_row,
    todo_project_sql,
    todo_scope_sql,
)
from pantaray_agents.local_runtime.todos.model import (
    AppendedSuggestion,
    AutoCompletion,
    LocalDate,
    Todo,
    TodoConversation,
    TodoId,
)
from pantaray_agents.local_runtime.todos.suggestion_appends import (
    read_appended_suggestions,
)

type TodoListSort = Literal["added", "due"]

# A checked TODO keeps its place: checking one never moves its row.
_LIST_ORDER: Final[dict[TodoListSort, str]] = {
    "added": "",
    "due": "todo.due_date IS NULL, todo.due_date, ",
}


@dataclass(frozen=True, slots=True)
class TodoEntry:
    todo: Todo
    conversation: TodoConversation
    # Pantaray's checks of it on what it observed, oldest first.
    auto_completions: tuple[AutoCompletion, ...]
    # The Suggestions added to its conversation, oldest first.
    appended: tuple[AppendedSuggestion, ...]


@dataclass(frozen=True, slots=True)
class TodoList:
    today: LocalDate
    items: tuple[TodoEntry, ...]


def read_todo(*, user_id: str, todo_id: TodoId) -> TodoEntry | None:
    with todo_db_connection() as connection:
        todo = read_todo_row(connection, user_id=user_id, todo_id=todo_id)
        if todo is None:
            return None
        (entry,) = read_entries(connection, user_id=user_id, todos=(todo,))
    return entry


def read_entries(
    connection: sqlite3.Connection, *, user_id: str, todos: Sequence[Todo]
) -> tuple[TodoEntry, ...]:
    """The TODOs with what goes with them, read in the caller's snapshot."""

    conversations = resolve_todo_conversations(connection, user_id=user_id, todos=todos)
    todo_ids = [todo.todo_id for todo in todos]
    completions = read_auto_completions(connection, user_id=user_id, todo_ids=todo_ids)
    appended = read_appended_suggestions(connection, user_id=user_id, todo_ids=todo_ids)
    return tuple(
        TodoEntry(
            todo=todo,
            conversation=conversations[todo.todo_id],
            auto_completions=completions[todo.todo_id],
            appended=appended[todo.todo_id],
        )
        for todo in todos
    )


def read_todo_list(
    *,
    user_id: str,
    scope: TodoScope,
    project: TodoProjectFilter,
    sort: TodoListSort,
    clock: TodoClock,
) -> TodoList:
    """Every open TODO not deleted and those checked in the last 7 days, by
    date added or by due date with no due date last, as `sort` asks."""

    scope_sql, scope_params = todo_scope_sql(scope)
    project_sql, project_params = todo_project_sql(project)
    # Design limit: every open TODO is read; page the list when a project
    # holds more than 1,000 open TODOs.
    sql = (
        f"SELECT {TODO_SELECT} FROM todo_items AS todo "
        "WHERE todo.user_id = :user_id AND todo.deleted_at IS NULL "
        "AND (todo.checked_at IS NULL OR todo.checked_at >= :checked_since) "
        f"AND {scope_sql} AND {project_sql} "
        f"ORDER BY {_LIST_ORDER[sort]}todo.created_at, todo.todo_id"
    )
    params = {
        "user_id": user_id,
        "checked_since": core.listed_checked_since(clock.now),
        **scope_params,
        **project_params,
    }
    with todo_db_connection() as connection:
        todos = [todo_from_row(row) for row in connection.execute(sql, params)]
        items = read_entries(connection, user_id=user_id, todos=todos)
    return TodoList(today=clock.today, items=items)


def read_deleted_todos(
    *, user_id: str, scope: TodoScope, clock: TodoClock
) -> tuple[Todo, ...]:
    """Deleted TODOs that can still be restored, most recently deleted first."""

    scope_sql, scope_params = todo_scope_sql(scope)
    with todo_db_connection() as connection:
        rows = connection.execute(
            f"SELECT {TODO_SELECT} FROM todo_items AS todo "
            "WHERE todo.user_id = :user_id AND todo.deleted_at IS NOT NULL "
            f"AND {scope_sql} ORDER BY todo.deleted_at DESC, todo.todo_id",
            {"user_id": user_id, **scope_params},
        ).fetchall()
    return tuple(
        todo
        for todo in map(todo_from_row, rows)
        if not core.purge_due(todo, now=clock.now)
    )


def read_purge_due_todos(*, user_id: str, now: str) -> tuple[TodoEntry, ...]:
    """Deleted TODOs past retention, with the conversations that go with them."""

    with todo_db_connection() as connection:
        rows = connection.execute(
            f"SELECT {TODO_SELECT} FROM todo_items AS todo "
            "WHERE todo.user_id = ? AND todo.deleted_at IS NOT NULL",
            (user_id,),
        ).fetchall()
        due = [
            todo for todo in map(todo_from_row, rows) if core.purge_due(todo, now=now)
        ]
        return read_entries(connection, user_id=user_id, todos=due)


def read_pickup_candidates(*, user_id: str, today: LocalDate) -> tuple[TodoEntry, ...]:
    """Open TODOs whose start date has come, with their conversations; one
    with no start date never matches `starts_on <= ?`.

    A superset of what the pickup starts: `pickup_target` decides.
    """

    # Design limit: every open TODO is read on each pass, those whose Action
    # already runs too, and the scan walks the user's TODOs started by today;
    # add a partial index on open TODOs when a pass exceeds 50 ms.
    with todo_db_connection() as connection:
        rows = connection.execute(
            f"SELECT {TODO_SELECT} FROM todo_items AS todo "
            "WHERE todo.user_id = ? AND todo.starts_on <= ? "
            "AND todo.checked_at IS NULL AND todo.deleted_at IS NULL "
            "ORDER BY todo.created_at, todo.todo_id",
            (user_id, today),
        ).fetchall()
        return read_entries(
            connection, user_id=user_id, todos=[todo_from_row(row) for row in rows]
        )


def read_todo_revision(*, user_id: str) -> int:
    """The user's TODO change counter, or 0 before the first TODO."""

    with todo_db_connection() as connection:
        row = connection.execute(
            "SELECT revision FROM todo_revisions WHERE user_id = ?", (user_id,)
        ).fetchone()
    return 0 if row is None else int(row[0])

"""The TODO a shown Suggestion became, or was added to, as its popup names it."""

from __future__ import annotations

from pantaray_agents.local_runtime.todos.clock import read_todo_clock
from pantaray_agents.local_runtime.todos.db import read_todo_row, todo_db_connection
from pantaray_agents.local_runtime.todos.display import (
    Done,
    HandedOver,
    Partial,
    Waiting,
    display_state,
)
from pantaray_agents.local_runtime.todos.model import Todo
from pantaray_agents.local_runtime.todos.reads import read_entries
from pantaray_agents.local_runtime.todos.suggestion_appends import (
    read_suggestion_append,
)
from pantaray_agents.local_runtime.todos.writes import suggestion_todo_id
from pantaray_agents.schema.overlay_bootstrap import (
    SuggestionTodoAppended,
    SuggestionTodoState,
    SuggestionTodoView,
)


def read_suggestion_todo(
    *, user_id: str, suggestion_id: str
) -> SuggestionTodoView | None:
    """None when the Suggestion has no TODO: the list was off, or it was not shown.

    The state is the TODO list's, read now; it is left out once an Action
    carries the work, whose conversation then shows how it stands, and for a
    TODO the Suggestion was added to, which may be in any state.
    """

    with todo_db_connection() as connection:
        found = read_suggestion_append(
            connection, user_id=user_id, suggestion_id=suggestion_id
        )
        todo_id = suggestion_todo_id(suggestion_id) if found is None else found[0]
        todo = read_todo_row(connection, user_id=user_id, todo_id=todo_id)
        if todo is None:
            return None
        (entry,) = read_entries(connection, user_id=user_id, todos=(todo,))
    if found is not None:
        return _view(todo, None, "notified" if found[1] else "quiet")
    if entry.conversation.kind == "action":
        return _view(todo, None, None)
    state = display_state(todo, entry.conversation, read_todo_clock().today)
    # Without an Action a Suggestion's TODO is only ever done, partial, waiting
    # or handed over.
    if not isinstance(state, Done | Partial | Waiting | HandedOver):
        raise ValueError(f"A Suggestion's TODO without an Action is {state.kind}")
    return _view(todo, state.kind, None)


def _view(
    todo: Todo,
    state: SuggestionTodoState | None,
    appended: SuggestionTodoAppended | None,
) -> SuggestionTodoView:
    return SuggestionTodoView(
        todo_id=todo.todo_id,
        text=todo.text,
        state=state,
        project_id=todo.project_id,
        organization_id=todo.organization_id,
        appended=appended,
    )

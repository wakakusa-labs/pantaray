"""The user's message in a TODO's conversation takes back a check the AI set."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_TODO_CONTINUE_REQUEST_TEXT,
    ActionMessageOrigin,
    ExistingActionTarget,
)
from pantaray_agents.local_runtime.todos import pickup
from pantaray_agents.local_runtime.todos.model import AutoCompletion, Todo
from pantaray_agents.local_runtime.todos.reads import read_todo
from pantaray_agents.local_runtime.todos.writes import (
    complete_todo_by_ai,
    create_todo_item,
    set_todo_check,
)

from .store_support import NOW, USER, send_message


def _todo_with_conversation(db: Path) -> tuple[str, ExistingActionTarget]:
    created = create_todo_item(
        user_id=USER,
        client_todo_id="c-1",
        project_id=None,
        organization_id=None,
        text="Revise the proposal",
        starts_on=None,
        due=None,
        clock=NOW,
    )
    assert isinstance(created, Todo)
    entry = read_todo(user_id=USER, todo_id=created.todo_id)
    assert entry is not None
    assert pickup.start_with_reply(user_id=USER, entry=entry, content="Go") is None
    with closing(sqlite3.connect(db)) as connection:
        action_id, run_id = connection.execute(
            "SELECT action_id, process_id FROM processes"
        ).fetchone()
    return created.todo_id, ExistingActionTarget(
        action_id=action_id, expected_process_id=run_id
    )


def _check(todo_id: str, how: str, action_id: str) -> None:
    if how == "judge":
        completed = complete_todo_by_ai(
            user_id=USER,
            todo_id=todo_id,
            run_id="insight-1",
            reason="Sent.",
            quotes=("Sent it.",),
            judging_started_at=NOW.now,
            started_action_id=action_id,
            clock=NOW,
        )
        assert isinstance(completed, AutoCompletion)
        return
    by = "ai" if how == "update_todo" else "user"
    set_todo_check(user_id=USER, todo_id=todo_id, by=by, checked=True, clock=NOW)


@pytest.mark.parametrize(
    ("how", "taken_back"),
    [("update_todo", True), ("judge", True), ("user", False)],
)
def test_the_users_message_takes_back_only_a_check_the_ai_set(
    db: Path, how: str, taken_back: bool
) -> None:
    todo_id, conversation = _todo_with_conversation(db)
    _check(todo_id, how, conversation.action_id)

    send_message(conversation, message_id="m-2", content="The layout is off.")

    entry = read_todo(user_id=USER, todo_id=todo_id)
    assert entry is not None
    assert (entry.todo.check is None) is taken_back
    # The judge's comment goes with its check, as when the user unchecks it.
    assert all(c.undone_at is not None for c in entry.auto_completions)


@pytest.mark.parametrize(
    ("origin", "content"),
    [("todo_pickup", ACTION_TODO_CONTINUE_REQUEST_TEXT), ("hook", "Weekly check")],
)
def test_a_turn_pantaray_starts_leaves_the_check(
    db: Path, origin: ActionMessageOrigin, content: str
) -> None:
    todo_id, conversation = _todo_with_conversation(db)
    _check(todo_id, "update_todo", conversation.action_id)

    send_message(conversation, message_id="m-2", content=content, origin=origin)

    entry = read_todo(user_id=USER, todo_id=todo_id)
    assert entry is not None and entry.todo.check is not None

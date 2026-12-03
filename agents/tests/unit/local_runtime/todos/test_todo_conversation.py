from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.todos.conversation import (
    resolve_todo_conversations,
    todo_message_id,
)
from pantaray_agents.local_runtime.todos.model import (
    ActionConversation,
    ActionRun,
    ActiveRun,
    ApprovalPendingRun,
    EndedRun,
    NoConversation,
    RecurrenceOrigin,
    SuggestionConversation,
    SuggestionOrigin,
    Todo,
    TodoConversation,
)

from .store_support import USER, T, execute, seed_action, seed_suggestion
from .support import make_todo


def _resolve(db: Path, *todos: Todo) -> list[TodoConversation]:
    with closing(sqlite3.connect(db)) as connection:
        found = resolve_todo_conversations(connection, user_id=USER, todos=todos)
    return [found[todo.todo_id] for todo in todos]


@pytest.mark.parametrize(
    ("status", "run", "expected"),
    [
        (
            "success",
            "completed",
            EndedRun("run-a", "success", "Sent the quote.", "end-a"),
        ),
        ("error", "failed", EndedRun("run-a", "error", None, "end-a")),
        ("processing", "running", ActiveRun("run-a")),
        ("processing", "paused", ApprovalPendingRun("run-a")),
    ],
)
def test_a_written_todo_finds_the_action_opened_with_its_message_id(
    db: Path, status: str, run: str, expected: ActionRun
) -> None:
    written = make_todo(todo_id="todo-w")
    recurrence = make_todo(
        todo_id="todo-r", origin=RecurrenceOrigin(previous_todo_id="todo-w")
    )
    final_output = "" if status == "error" else "**Sent** the quote.\nDetails."
    seed_action(
        db,
        "a",
        message_id=todo_message_id("todo-w"),
        status=status,
        run=run,
        final_output=final_output,
    )

    assert _resolve(db, written, recurrence) == [
        ActionConversation(action_id="a", latest_run=expected),
        NoConversation(),
    ]


def test_a_suggestion_todo_is_the_suggestions_conversation_until_an_action_takes_it(
    db: Path,
) -> None:
    for suggestion_id in ("s-alone", "s-accepted", "s-replied", "s-picked"):
        seed_suggestion(db, suggestion_id)
    seed_action(db, "accepted", message_id="m-1", suggestion_id="s-accepted")
    seed_action(db, "replied", message_id="m-2", reply_to="s-replied")
    seed_action(db, "picked", message_id=todo_message_id("todo-picked"))
    todos = [
        make_todo(todo_id=f"todo-{name}", origin=SuggestionOrigin(f"s-{name}", "work"))
        for name in ("alone", "accepted", "replied", "picked", "gone")
    ]

    assert [
        conversation.action_id
        if isinstance(conversation, ActionConversation)
        else conversation
        for conversation in _resolve(db, *todos)
    ] == [
        SuggestionConversation(suggestion_id="s-alone", answered=False),
        "accepted",
        "replied",
        "picked",
        # The Suggestion was deleted from history: nothing is left to open.
        NoConversation(),
    ]


def test_a_later_run_that_ends_names_its_own_completion(db: Path) -> None:
    # Catches the completion of an earlier run standing in for the latest one,
    # which would leave the TODO's new final output marked as seen.
    todo = make_todo(todo_id="todo-w")
    seed_action(db, "a", message_id=todo_message_id("todo-w"))
    execute(
        db,
        f"""
        INSERT INTO processes(process_id, user_id, kind, status, action_id,
          started_at, updated_at, heartbeat_at, next_event_seq, terminal_event_id)
          VALUES ('run-b', '{USER}', 'action', 'completed', 'a', '{T}', '{T}', '{T}',
                  1, 'end-b');
        INSERT INTO agent_action_steps(step_id, action_id, user_id, step_number,
          local_step_number, short_step_id, step_type, step_name, status, goal_handle,
          user_message_id, user_message_json, user_request_text, accepted_sequence,
          adopted_process_id, created_at) VALUES ('user-b', 'a', '{USER}', 2, 2,
          'S-2-USER', 'user_request', 'user_request', 'success', 'S', 'm-2', '{{}}',
          'again', 2, 'run-b', '{T}');
        """,
    )

    assert _resolve(db, todo) == [
        ActionConversation(
            action_id="a",
            latest_run=EndedRun("run-b", "success", "Sent the quote.", "end-b"),
        )
    ]

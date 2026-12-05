"""Which conversation may take a look-back's next step, read in the caller's
transaction.

Only work the user started and still has open: the conversation holds one of
the user's own messages (a request, a reply, or a suggestion they accepted),
they did not stop it, and its TODO is open, started, not put back to its start,
and not waiting on the user to approve deleting it. The submit boundary reads
this again in the transaction that stores the turn, so work the user closes or
sets aside meanwhile never takes it.
"""

from __future__ import annotations

import sqlite3
from typing import Final

from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_USER_STEP_NAME,
)
from pantaray_agents.local_runtime.todos.action_link import served_todo_id
from pantaray_agents.local_runtime.todos.conversation import (
    resolve_todo_conversations,
)
from pantaray_agents.local_runtime.todos.db import read_todo_row
from pantaray_agents.local_runtime.todos.display import takes_unasked_turn
from pantaray_agents.local_runtime.todos.model import ActionConversation, LocalDate

_STARTED_BY_USER_SQL: Final = """
SELECT 1 FROM agent_actions AS action
WHERE action.user_id = :user_id AND action.action_id = :action_id
  AND action.status <> 'canceled'
  AND EXISTS (SELECT 1 FROM agent_action_steps
              WHERE user_id = :user_id AND action_id = action.action_id
                AND step_type = 'user_request' AND step_name = :user_step)
"""


def takes_look_back_turn(
    connection: sqlite3.Connection, *, user_id: str, action_id: str, today: LocalDate
) -> bool:
    """Whether ``action_id`` may take a look-back's next step now."""

    if (
        connection.execute(
            _STARTED_BY_USER_SQL,
            {
                "user_id": user_id,
                "action_id": action_id,
                "user_step": ACTION_USER_STEP_NAME,
            },
        ).fetchone()
        is None
    ):
        return False
    todo_id = served_todo_id(connection, user_id=user_id, action_id=action_id)
    todo = (
        None
        if todo_id is None
        else read_todo_row(connection, user_id=user_id, todo_id=todo_id)
    )
    if todo is None or (
        todo.deletion_request is not None and todo.deletion_request.state == "pending"
    ):
        return False
    conversation = resolve_todo_conversations(
        connection, user_id=user_id, todos=(todo,)
    )[todo.todo_id]
    return (
        isinstance(conversation, ActionConversation)
        and conversation.action_id == action_id
        and takes_unasked_turn(todo, conversation, today)
    )


__all__ = ["takes_look_back_turn"]

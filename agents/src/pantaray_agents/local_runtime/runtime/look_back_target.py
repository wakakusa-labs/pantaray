"""Which conversation may take a look-back's next step, read in the caller's
transaction.

Only work the user started or wrote down, and still has open: the conversation
holds one of the user's own messages (a request, a reply, words the chat
relayed, or a suggestion they accepted), or its TODO is one the user wrote,
which Pantaray may have started without a word from them. A conversation with
only Pantaray's or the chat's own words on an AI-written TODO, such as a
suggestion nobody took up, takes none. The user must not have stopped it, and
its TODO must be open, started, not put back to its start, and not waiting on
the user to approve deleting it. The submit boundary reads this again in the
transaction that stores the turn, so work the user closes or sets aside
meanwhile never takes it.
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

_NOT_STOPPED_SQL: Final = """
SELECT 1 FROM agent_actions
WHERE user_id = ? AND action_id = ? AND status <> 'canceled'
"""
# A USER row with the user's own words: not a resume, pickup, hook or look-back
# row, nor the chat's own instruction (a hand-off that relays none of the
# user's messages), nor a legacy row that cannot say who wrote it.
_USER_SPOKE_SQL: Final = """
SELECT 1 FROM agent_action_steps
WHERE user_id = :user_id AND action_id = :action_id
  AND step_type = 'user_request' AND step_name = :user_step
  AND user_message_json IS NOT NULL
  AND NOT (json_extract(user_message_json, '$.chat_handoff') IS NOT NULL
           AND json_array_length(user_message_json,
                                 '$.chat_handoff.relayed_item_ids') = 0
           AND json_extract(user_message_json, '$.suggestion_approval') IS NULL)
LIMIT 1
"""


def takes_look_back_turn(
    connection: sqlite3.Connection, *, user_id: str, action_id: str, today: LocalDate
) -> bool:
    """Whether ``action_id`` may take a look-back's next step now."""

    if connection.execute(_NOT_STOPPED_SQL, (user_id, action_id)).fetchone() is None:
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
    if (
        todo.author != "user"
        and connection.execute(
            _USER_SPOKE_SQL,
            {
                "user_id": user_id,
                "action_id": action_id,
                "user_step": ACTION_USER_STEP_NAME,
            },
        ).fetchone()
        is None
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

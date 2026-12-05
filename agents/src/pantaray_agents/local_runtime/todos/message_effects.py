"""What a message accepted into an Action changes about the TODO that Action
works on, in the transaction that accepts it."""

from __future__ import annotations

import sqlite3

from pantaray_agents.local_runtime.runtime.action_message_models import (
    NewActionTarget,
    SubmitActionMessageCommand,
)
from pantaray_agents.local_runtime.todos.action_link import served_todo_id
from pantaray_agents.local_runtime.todos.db import count_todo_change
from pantaray_agents.local_runtime.todos.writes import reopen_todo_on_user_message


def record_todo_message(
    connection: sqlite3.Connection,
    *,
    command: SubmitActionMessageCommand,
    action_id: str,
) -> None:
    """A new Action handed a TODO now shows on it: counted with the Action, so
    the open windows read again exactly when it exists. A message the user
    wrote reopens the TODO (`reopen_todo_on_user_message`); a resume, a pickup
    or a task coming due carries no words of theirs and changes nothing."""

    target = command.target
    if isinstance(target, NewActionTarget) and command.message.todo_handoff is not None:
        count_todo_change(connection, user_id=command.user_id)
    if command.origin != "user":
        return
    todo_id = served_todo_id(connection, user_id=command.user_id, action_id=action_id)
    if todo_id is None:
        return
    reopen_todo_on_user_message(
        connection,
        user_id=command.user_id,
        todo_id=todo_id,
        takes_up_suggestion=isinstance(target, NewActionTarget)
        and target.reply_to_suggestion_id is not None,
    )


__all__ = ["record_todo_message"]

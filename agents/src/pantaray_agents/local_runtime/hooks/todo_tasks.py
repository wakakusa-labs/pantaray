"""The tasks a Suggestion sets up with its TODO.

A Suggestion that says Pantaray will carry on later saves that follow-up with
its TODO, in the transaction that saves the TODO, before any conversation
exists. The task belongs to the TODO (migration 0171): each fire continues the
TODO's conversation, opening the Suggestion's on the first one, and the TODO's
check switches it off and its deletion deletes it.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from typing import Final, Literal

from pantaray_agents.utils.timestamps import iso_z

from .states import first_fire_after
from .tasks import TASK_HOOK_PREFIX, Task, trigger_json

_NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_URL, "pantaray:todo_task:v1")


def todo_task_id(todo_id: str, index: int) -> str:
    """The id of the TODO's ``index``-th task; a repeated save finds it."""

    stem = uuid.uuid5(_NAMESPACE, f"{todo_id}:{index}").hex[:12]
    return f"{TASK_HOOK_PREFIX}todo-{stem}"


def save_todo_task_in_connection(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    todo_id: str,
    task: Task,
    now: datetime,
) -> Literal["ended"] | None:
    """Save the TODO's task in the caller's transaction; "ended" when its first
    run would come at or after its until, so it would never run. A task already
    saved under its id is kept as it is."""

    first_fire_at = first_fire_after(task.trigger, now)
    until = task.schedule.until
    if first_fire_at is not None and until is not None and first_fire_at >= until:
        return "ended"
    connection.execute(
        """INSERT INTO user_hooks(user_id, hook_id, origin_todo_id, trigger_json,
             until, message, next_fire_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(user_id, hook_id) DO NOTHING""",
        (
            user_id,
            task.hook_id,
            todo_id,
            trigger_json(task.schedule),
            None if until is None else iso_z(until),
            task.message,
            None if first_fire_at is None else iso_z(first_fire_at),
        ),
    )
    return None


__all__ = ["save_todo_task_in_connection", "todo_task_id"]

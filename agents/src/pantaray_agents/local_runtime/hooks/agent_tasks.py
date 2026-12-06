"""The tasks an Action sets up from its conversation.

The Action's hook tools are the one writer of ``user_hooks``. A task they save
continues the conversation that saved it, or starts a new TODO's conversation
on each fire, and is saved only once it was approved in that conversation: one
approval saves exactly what was approved. The tools also reach the tasks of
the TODO the conversation serves (`OWNED_BY_CONVERSATION`): each fire of such a
task continues this conversation, and replacing it keeps it the TODO's. A
conversation holds one task per definition. Deleting the conversation deletes
the tasks it asked for through the table's references.
"""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Literal

from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.local_runtime.storage.transactions import immediate_transaction
from pantaray_agents.local_runtime.storage.users import ensure_user_row
from pantaray_agents.utils.timestamps import iso_z

from .controls import (
    OWNED_BY_CONVERSATION,
    NewConversation,
    TaskRow,
    conversation_owner,
    read_tasks,
)
from .states import first_fire_after
from .tasks import TASK_HOOK_PREFIX, Task, trigger_json

TaskChange = Literal["create", "update"]
# not_found: no task of this conversation has the id; exists: a create that
# already ran; ended: its first run would come at or after its until, so it
# would never run.
TaskRefusal = Literal["not_found", "exists", "ended"]


@dataclass(frozen=True, slots=True)
class SameTask:
    """Another task of the conversation with the definition a save asked for."""

    hook_id: str


# paused: switched off, or stopped by failures in a row.
TaskState = Literal["on", "paused"]


@dataclass(frozen=True, slots=True)
class OwnedTask:
    state: TaskState
    # The task belongs to the TODO the conversation serves, not to the
    # conversation: it has no target, title or place of its own.
    of_todo: bool


_NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_URL, "pantaray:agent_task:v1")
# Where a fire goes is part of the definition, as when and what it sends. A
# TODO's task goes to the conversation that serves its TODO, which is the one
# saving, as `OWNED_BY_CONVERSATION` selects only that TODO's tasks.
_TARGET: Final = (
    "CASE WHEN origin_todo_id IS NULL THEN target_action_id ELSE :action_id END"
)
_CHANGED: Final = (
    f"(trigger_json, until, message, {_TARGET}, title, organization_id,"
    " project_id) IS NOT (:trigger_json, :until, :message, :target_action_id,"
    " :title, :organization_id, :project_id)"
)


def new_task_id(tool_request_id: str) -> str:
    """The id a create names; one per tool request, so a repeat finds it."""

    stem = uuid.uuid5(_NAMESPACE, tool_request_id).hex[:12]
    return f"{TASK_HOOK_PREFIX}conversation-{stem}"


def _connect(db_path: Path, busy_timeout_ms: int) -> closing[sqlite3.Connection]:
    connection = sqlite3.connect(db_path)
    configure_connection(connection, busy_timeout_ms)
    return closing(connection)


def conversation_task_state(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, action_id: str, hook_id: str
) -> OwnedTask | None:
    """``hook_id`` as a task this conversation owns: whether it is on, or
    paused (switched off, or stopped by failures), and whether it is its
    TODO's; None when the conversation has no such task."""

    with _connect(db_path, busy_timeout_ms) as connection:
        row = connection.execute(
            f"""SELECT enabled = 1 AND stopped_reason IS NULL,
                       origin_todo_id IS NOT NULL
                FROM user_hooks
                WHERE user_id = :user_id AND hook_id = :hook_id
                  AND {OWNED_BY_CONVERSATION}""",  # noqa: S608
            {
                **conversation_owner(connection, user_id=user_id, action_id=action_id),
                "hook_id": hook_id,
            },
        ).fetchone()
    if row is None:
        return None
    return OwnedTask(state="on" if row[0] else "paused", of_todo=bool(row[1]))


def save_task(
    *,
    db_path: Path,
    busy_timeout_ms: int,
    user_id: str,
    action_id: str,
    change: TaskChange,
    task: Task,
    new_conversation: NewConversation | None,
    now: datetime,
    resume: bool,
) -> TaskRefusal | SameTask | None:
    """Save the approved task, asked for by the conversation ``action_id``,
    which each fire continues, or which starts ``new_conversation`` on each
    fire; an update replaces one of the tasks it owns, and a TODO's task stays
    the TODO's: it takes no ``new_conversation``.

    With ``resume`` (the user's own yes) a paused task is switched back on, its
    failures cleared; without it, an update keeps the task as it is at the
    moment of saving, so a pause the user or failures made meanwhile stays. A
    create, or an update, whose definition another of the conversation's tasks
    already has, on or paused, saves nothing and names that task. A changed definition starts its
    schedule
    afresh at its first occurrence after ``now``, so a spent at moved later
    fires on its new time and an every saved mid-period waits for its next
    occurrence; saving the same definition again keeps the schedule.
    """

    # Computed once: the time checked against until is the time stored.
    first_fire_at = first_fire_after(task.trigger, now)
    until = task.schedule.until
    if first_fire_at is not None and until is not None and first_fire_at >= until:
        return "ended"
    values = {
        "user_id": user_id,
        "hook_id": task.hook_id,
        "action_id": action_id,
        "trigger_json": trigger_json(task.schedule),
        "until": None if until is None else iso_z(until),
        "message": task.message,
        "next_fire_at": None if first_fire_at is None else iso_z(first_fire_at),
        "target_action_id": action_id if new_conversation is None else None,
        "title": None if new_conversation is None else new_conversation.title,
        "organization_id": None
        if new_conversation is None
        else new_conversation.organization_id,
        "project_id": None if new_conversation is None else new_conversation.project_id,
        "resume": int(resume),
    }
    with _connect(db_path, busy_timeout_ms) as connection:
        with immediate_transaction(connection):
            values |= conversation_owner(
                connection, user_id=user_id, action_id=action_id
            )
            # Another of the conversation's tasks with this definition: an
            # update counts every task but the one it replaces.
            same = connection.execute(
                f"""SELECT hook_id FROM user_hooks
                    WHERE user_id = :user_id AND {OWNED_BY_CONVERSATION}
                      AND hook_id != :hook_id AND NOT {_CHANGED}""",  # noqa: S608
                values,
            ).fetchone()
            if same is not None:
                return SameTask(hook_id=str(same[0]))
            if change == "create":
                ensure_user_row(connection, user_id=user_id)
                inserted = connection.execute(
                    """INSERT INTO user_hooks(user_id, hook_id, origin_action_id,
                         target_action_id, title, organization_id, project_id,
                         trigger_json, until, message, next_fire_at)
                       VALUES (:user_id, :hook_id, :action_id, :target_action_id,
                         :title, :organization_id, :project_id, :trigger_json,
                         :until, :message, :next_fire_at)
                       ON CONFLICT(user_id, hook_id) DO NOTHING""",
                    values,
                )
                return None if inserted.rowcount == 1 else "exists"
            # Every SET reads the row as it was before the update.
            updated = connection.execute(
                f"""UPDATE user_hooks SET
                     version = version + ({_CHANGED}),
                     next_fire_at = CASE WHEN {_CHANGED}
                       THEN :next_fire_at ELSE next_fire_at END,
                     trigger_json = :trigger_json, until = :until,
                     message = :message,
                     target_action_id = CASE WHEN origin_todo_id IS NULL
                       THEN :target_action_id END,
                     title = :title, organization_id = :organization_id,
                     project_id = :project_id,
                     enabled = CASE WHEN :resume THEN 1 ELSE enabled END,
                     failure_count = CASE WHEN :resume THEN 0 ELSE failure_count END,
                     stopped_reason = CASE WHEN :resume THEN NULL
                       ELSE stopped_reason END
                   WHERE user_id = :user_id AND hook_id = :hook_id
                     AND {OWNED_BY_CONVERSATION}""",  # noqa: S608
                values,
            )
    return None if updated.rowcount == 1 else "not_found"


def list_conversation_tasks(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, action_id: str
) -> tuple[TaskRow, ...]:
    """The tasks the conversation ``action_id`` owns, in id order."""

    with _connect(db_path, busy_timeout_ms) as connection:
        return read_tasks(connection, user_id=user_id, origin=action_id)


def delete_task(
    *, db_path: Path, busy_timeout_ms: int, user_id: str, action_id: str, hook_id: str
) -> TaskRefusal | None:
    """Delete one of the conversation's tasks with its state and inbox."""

    with _connect(db_path, busy_timeout_ms) as connection, connection:
        deleted = connection.execute(
            f"""DELETE FROM user_hooks
                WHERE user_id = :user_id AND hook_id = :hook_id
                  AND {OWNED_BY_CONVERSATION}""",  # noqa: S608
            {
                **conversation_owner(connection, user_id=user_id, action_id=action_id),
                "hook_id": hook_id,
            },
        )
    return None if deleted.rowcount == 1 else "not_found"


__all__ = [
    "OwnedTask",
    "SameTask",
    "TaskChange",
    "TaskRefusal",
    "TaskState",
    "conversation_task_state",
    "delete_task",
    "list_conversation_tasks",
    "new_task_id",
    "save_task",
]

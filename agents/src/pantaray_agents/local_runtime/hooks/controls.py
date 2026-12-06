"""Which hooks may fire for an owner.

A built-in hook always fires. A task is a row of ``user_hooks``; it fires only
while it is enabled and not stopped.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from pantaray_agents.hooks.definitions import HookDefinition
from pantaray_agents.local_runtime.todos.action_link import served_todo_id
from pantaray_agents.utils.timestamps import parse_iso_z

from .tasks import Task, stored_task

StoppedReason = Literal["start_failed", "turn_failed"]
TurnResult = Literal["completed", "failed", "canceled", "not_started"]


@dataclass(frozen=True, slots=True)
class RunState:
    last_message_id: str | None
    # None while the latest turn has not ended.
    last_result: TurnResult | None
    failure_count: int
    stopped_reason: StoppedReason | None


@dataclass(frozen=True, slots=True)
class NewConversation:
    """Start a new conversation on each fire, as that of a new TODO titled
    ``title`` in the organization or project named (neither: none)."""

    title: str
    organization_id: str | None
    project_id: str | None


@dataclass(frozen=True, slots=True)
class TodoTarget:
    """Continue the conversation of the TODO the task belongs to, opening it on
    the first fire when the TODO has none yet."""

    todo_id: str


@dataclass(frozen=True, slots=True)
class TaskRow:
    task: Task
    # Grows when the definition changes; a fire binds to the one it read.
    version: int
    # The conversation that asked for the task; None for a TODO's task, which
    # a Suggestion set up with its TODO before any conversation existed.
    origin_action_id: str | None
    # The conversation each fire continues, how each fire starts one, or the
    # TODO whose conversation it continues.
    target: str | NewConversation | TodoTarget
    enabled: bool
    next_fire_at: datetime | None
    run: RunState
    # When it last started listening (migration 0168).
    listening_since: datetime

    @property
    def hook(self) -> HookDefinition:
        return self.task.definition(
            self.target if isinstance(self.target, str) else None
        )


@dataclass(frozen=True, slots=True)
class ActiveHooks:
    """The hooks that may fire now, and the tasks among them."""

    hooks: tuple[HookDefinition, ...]
    tasks: Mapping[str, TaskRow]


# The tasks a conversation owns: those it asked for, and those of the TODO it
# serves, whose fires continue it. Its parameters come from `conversation_owner`.
OWNED_BY_CONVERSATION: Final = (
    "(origin_action_id = :action_id OR origin_todo_id = :served_todo_id)"
)


def conversation_owner(
    connection: sqlite3.Connection, *, user_id: str, action_id: str
) -> dict[str, str | None]:
    """The parameters of `OWNED_BY_CONVERSATION` for the conversation
    ``action_id``, read in the caller's transaction."""

    return {
        "user_id": user_id,
        "action_id": action_id,
        "served_todo_id": served_todo_id(
            connection, user_id=user_id, action_id=action_id
        ),
    }


def read_tasks(
    connection: sqlite3.Connection, *, user_id: str, origin: str | None = None
) -> tuple[TaskRow, ...]:
    """The owner's tasks in id order; only those the conversation ``origin``
    owns when set."""

    params: dict[str, str | None] = {"user_id": user_id}
    where = ""
    if origin is not None:
        params = conversation_owner(connection, user_id=user_id, action_id=origin)
        where = f"AND {OWNED_BY_CONVERSATION}"
    rows = connection.execute(
        f"""SELECT hook_id, trigger_json, until, message, version, origin_action_id,
                  target_action_id, enabled, next_fire_at, last_message_id,
                  last_result, failure_count, stopped_reason, title,
                  organization_id, project_id, listening_since, origin_todo_id
           FROM user_hooks
           WHERE user_id = :user_id {where}
           ORDER BY hook_id""",  # noqa: S608
        params,
    ).fetchall()
    return tuple(
        TaskRow(
            task=stored_task(str(row[0]), str(row[1]), row[2], str(row[3])),
            version=int(row[4]),
            origin_action_id=row[5],
            target=_target(
                target_action_id=row[6],
                title=row[13],
                organization_id=row[14],
                project_id=row[15],
                origin_todo_id=row[17],
            ),
            enabled=bool(row[7]),
            next_fire_at=None if row[8] is None else parse_iso_z(row[8]),
            run=RunState(
                last_message_id=row[9],
                last_result=row[10],
                failure_count=int(row[11]),
                stopped_reason=row[12],
            ),
            listening_since=parse_iso_z(str(row[16])),
        )
        for row in rows
    )


def _target(
    *,
    target_action_id: str | None,
    title: str | None,
    organization_id: str | None,
    project_id: str | None,
    origin_todo_id: str | None,
) -> str | NewConversation | TodoTarget:
    # A TODO's task has neither a target nor a title; a conversation's has a
    # title exactly when it has no target (migration 0171).
    if origin_todo_id is not None:
        return TodoTarget(todo_id=origin_todo_id)
    if target_action_id is None:
        return NewConversation(
            title=str(title), organization_id=organization_id, project_id=project_id
        )
    return target_action_id


def hook_turn_is_current(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    hook_id: str,
    version: int,
    message_id: str,
) -> bool:
    """Whether the task, of ``version``, may still send the turn it claimed
    with ``message_id``: it is on, not stopped, and that turn is its latest.
    Read in the transaction that stores the turn."""

    return (
        connection.execute(
            """SELECT 1 FROM user_hooks
               WHERE user_id = ? AND hook_id = ? AND version = ? AND enabled = 1
                 AND stopped_reason IS NULL AND last_message_id = ?""",
            (user_id, hook_id, version, message_id),
        ).fetchone()
        is not None
    )


def active_hooks(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    builtins: Sequence[HookDefinition],
) -> ActiveHooks:
    tasks = {
        row.task.hook_id: row
        for row in read_tasks(connection, user_id=user_id)
        if row.enabled and row.run.stopped_reason is None
    }
    return ActiveHooks(
        hooks=(*builtins, *(row.hook for row in tasks.values())),
        tasks=tasks,
    )


def set_enabled_in_connection(
    connection: sqlite3.Connection, *, user_id: str, hook_id: str, enabled: bool
) -> bool:
    """Switch a task; enabling a stopped one also clears its failures. False
    when no task has the id."""

    return (
        connection.execute(
            """UPDATE user_hooks SET enabled = :enabled,
                 failure_count = CASE WHEN :enabled THEN 0 ELSE failure_count END,
                 stopped_reason = CASE WHEN :enabled THEN NULL ELSE stopped_reason END
               WHERE user_id = :user_id AND hook_id = :hook_id""",
            {"user_id": user_id, "hook_id": hook_id, "enabled": int(enabled)},
        ).rowcount
        == 1
    )

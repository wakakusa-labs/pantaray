"""Tell a TODO's conversation the project the TODO belongs to now.

The conversation learns the TODO's project from its first message: the
pickup's hand-off, or the project of the Suggestion it accepted. The user may
move the TODO afterwards, so each USER message of the conversation compares
the TODO's project with the one the conversation was last told and, when they
differ, carries the project it belongs to now, or that it belongs to none.
Projects are compared by name, the one thing every telling carries; a user's
project names are unique. Read in the submit transaction.
"""

from __future__ import annotations

import sqlite3
from typing import Final

from pantaray_agents.local_runtime.runtime.action_message_models import (
    ExistingActionTarget,
    SubmitActionMessageCommand,
)
from pantaray_agents.local_runtime.todos.db import read_todo_row
from pantaray_agents.local_runtime.todos.model import Todo, TodoId
from pantaray_agents.local_runtime.tooling.repository.workspace_settings import (
    load_workspace_settings_in_connection,
)
from pantaray_agents.local_runtime.tooling.repository.workspace_settings_models import (
    WorkspaceSettings,
)
from pantaray_agents.schema.agent.action_message import (
    ActionUserMessageInput,
    TodoHandoffProject,
    TodoProjectChangeInput,
)
from pantaray_agents.schema.agent.action_message_codec import (
    parse_action_user_message,
)

# A message withdrawn before a run took it in is gone, so the next one tells again.
_LAST_TOLD_SQL: Final = """
SELECT json_extract(user_message_json, '$.todo_project_change.project.display_name')
FROM agent_action_steps
WHERE user_id = ? AND action_id = ? AND step_type = 'user_request'
  AND json_type(user_message_json, '$.todo_project_change') = 'object'
ORDER BY accepted_sequence DESC
LIMIT 1
"""
_FIRST_MESSAGE_SQL: Final = """
SELECT step.user_message_json
FROM agent_actions AS action
JOIN agent_action_steps AS step
  ON step.user_id = action.user_id AND step.action_id = action.action_id
 AND step.user_message_id = action.initial_user_message_id
WHERE action.user_id = ? AND action.action_id = ?
"""


def todo_project(todo: Todo, settings: WorkspaceSettings) -> TodoHandoffProject | None:
    """The TODO's project with the folders the Action composer would send for it."""

    project = next(
        (p for p in settings.projects if p.project_id == todo.project_id), None
    )
    if project is None:
        return None
    return TodoHandoffProject(
        display_name=project.display_name,
        paths=tuple(
            folder.real_path
            for folder in settings.folders
            if project.project_id in folder.project_ids
        ),
    )


def tell_todo_project(
    connection: sqlite3.Connection,
    command: SubmitActionMessageCommand,
    *,
    todo_id: TodoId,
) -> SubmitActionMessageCommand:
    """The command whose message carries the TODO's project when the
    conversation was last told another one."""

    todo = read_todo_row(connection, user_id=command.user_id, todo_id=todo_id)
    if todo is None:
        return command
    project = todo_project(
        todo,
        load_workspace_settings_in_connection(
            connection=connection, user_id=command.user_id
        ),
    )
    current = None if project is None else project.display_name
    if current == _last_told(connection, command):
        return command
    message = command.message.model_copy(
        update={"todo_project_change": TodoProjectChangeInput(project=project)}
    )
    return command.model_copy(update={"message": message})


def _last_told(
    connection: sqlite3.Connection, command: SubmitActionMessageCommand
) -> str | None:
    """The name of the project the conversation was last told; None for none."""

    target = command.target
    if not isinstance(target, ExistingActionTarget):
        return _first_told(command.message)
    told = connection.execute(
        _LAST_TOLD_SQL, (command.user_id, target.action_id)
    ).fetchone()
    if told is not None:
        return None if told[0] is None else str(told[0])
    (first_json,) = connection.execute(
        _FIRST_MESSAGE_SQL, (command.user_id, target.action_id)
    ).fetchone()
    return _first_told(parse_action_user_message(str(first_json)))


def _first_told(first: ActionUserMessageInput) -> str | None:
    if first.todo_handoff is not None:
        project = first.todo_handoff.project
        return None if project is None else project.display_name
    if first.suggestion_approval is not None:
        return first.suggestion_approval.project_name
    return None


__all__ = ["tell_todo_project", "todo_project"]

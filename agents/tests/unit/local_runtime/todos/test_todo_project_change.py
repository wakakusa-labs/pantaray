"""A TODO moved to another project after its conversation started tells the
conversation once, in the next USER message, where the TODO belongs now."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pantaray_agents.local_runtime.runtime.action_message_withdrawal import (
    withdraw_action_message,
)
from pantaray_agents.local_runtime.runtime.action_messages import (
    ExistingActionTarget,
    SubmitActionMessageCommand,
    submit_action_message,
)
from pantaray_agents.local_runtime.todos import pickup
from pantaray_agents.local_runtime.todos.model import Todo
from pantaray_agents.local_runtime.todos.writes import create_todo_item, set_todo_place
from pantaray_agents.local_runtime.tooling.repository.workspace_settings import (
    create_workspace_folder,
)
from pantaray_agents.schema.agent.action_message import ActionUserMessageInput

from .store_support import NOW, USER, T, execute


def _todo(project_id: str | None) -> Todo:
    created = create_todo_item(
        user_id=USER,
        client_todo_id="c-1",
        project_id=project_id,
        organization_id=None,
        text="Send the quote",
        starts_on="2026-11-04",
        due=None,
        clock=NOW,
    )
    assert isinstance(created, Todo)
    return created


def _folder(db: Path, tmp_path: Path, name: str, project_id: str) -> str:
    folder = tmp_path / name
    folder.mkdir()
    create_workspace_folder(
        db_path=db,
        busy_timeout_ms=1_000,
        user_id=USER,
        real_path=folder,
        display_name=name,
        organization_ids=(),
        project_ids=(project_id,),
        now=T,
    )
    return str(folder.resolve())


def _move(
    todo: Todo, *, project_id: str | None, organization_id: str | None = None
) -> None:
    moved = set_todo_place(
        user_id=USER,
        todo_id=todo.todo_id,
        project_id=project_id,
        organization_id=organization_id,
    )
    assert isinstance(moved, Todo)


def _send(action_id: str, run_id: str, message_id: str) -> None:
    submit_action_message(
        SubmitActionMessageCommand(
            user_id=USER,
            origin="user",
            target=ExistingActionTarget(
                action_id=action_id, expected_process_id=run_id
            ),
            message=ActionUserMessageInput(message_id=message_id, content="Go on"),
        )
    )


def _told(db: Path, message_id: str) -> tuple[object, str]:
    """The message's `todo_project_change` and its request text."""

    with closing(sqlite3.connect(db)) as connection:
        (message_json, text) = connection.execute(
            "SELECT user_message_json, user_request_text FROM agent_action_steps "
            "WHERE user_message_id = ?",
            (message_id,),
        ).fetchone()
    return json.loads(message_json)["todo_project_change"], str(text)


def _conversation(db: Path) -> tuple[str, str]:
    pickup.pick_up_todos(user_id=USER)
    with closing(sqlite3.connect(db)) as connection:
        (action_id, run_id) = connection.execute(
            "SELECT action_id, process_id FROM processes"
        ).fetchone()
    return str(action_id), str(run_id)


def test_a_moved_todo_tells_its_conversation_once_each_time_it_moves(
    db: Path, tmp_path: Path
) -> None:
    execute(
        db,
        f"""INSERT INTO workspace_projects(project_id, user_id, display_name,
          created_at, updated_at) VALUES ('project-2', '{USER}', 'Two', '{T}', '{T}')""",
    )
    _folder(db, tmp_path, "one", "project-1")
    two = _folder(db, tmp_path, "two", "project-2")
    todo = _todo("project-1")
    action_id, run_id = _conversation(db)

    # Not moved: the first message told the project.
    _send(action_id, run_id, "m-1")
    assert _told(db, "m-1")[0] is None

    _move(todo, project_id="project-2")
    # A resent message is the same message, told once.
    for message_id in ("m-2", "m-2"):
        _send(action_id, run_id, message_id)
    change, text = _told(db, "m-2")
    assert change == {"project": {"display_name": "Two", "paths": [two]}}
    assert (
        "The TODO this task works on now belongs to this workspace project:\n"
        f"- Two: {two}"
    ) in text
    _send(action_id, run_id, "m-3")
    assert _told(db, "m-3")[0] is None

    # Withdrawn before a run took it in, the telling goes with the next message.
    _move(todo, project_id=None, organization_id="org-a")
    _send(action_id, run_id, "m-4")
    with closing(sqlite3.connect(db)) as connection:
        (step_id,) = connection.execute(
            "SELECT step_id FROM agent_action_steps WHERE user_message_id = 'm-4'"
        ).fetchone()
    withdraw_action_message(user_id=USER, action_id=action_id, step_id=step_id)
    _send(action_id, run_id, "m-5")
    change, text = _told(db, "m-5")
    assert change == {"project": None}
    assert "The TODO this task works on now belongs to no project." in text

    # Another organization with no project before and after is no news.
    _move(todo, project_id=None, organization_id="org-b")
    _send(action_id, run_id, "m-6")
    assert _told(db, "m-6")[0] is None

    _move(todo, project_id="project-2")
    _send(action_id, run_id, "m-7")
    assert _told(db, "m-7")[0] == {"project": {"display_name": "Two", "paths": [two]}}


def test_a_todo_in_no_project_moved_between_organizations_tells_nothing(
    db: Path,
) -> None:
    todo = _todo(None)
    action_id, run_id = _conversation(db)

    _move(todo, project_id=None, organization_id="org-a")
    _send(action_id, run_id, "m-1")
    assert _told(db, "m-1")[0] is None

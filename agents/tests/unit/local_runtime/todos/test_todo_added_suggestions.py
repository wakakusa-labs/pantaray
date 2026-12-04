"""A Suggestion added to a TODO reaches the TODO's Action once, with its files,
in the next USER message of the TODO's conversation."""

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
from pantaray_agents.local_runtime.todos.reads import read_todo
from pantaray_agents.local_runtime.todos.writes import create_todo_item
from pantaray_agents.local_runtime.tooling.action_session_temp_paths import (
    resolve_action_storage_paths,
    resolve_suggestion_artifacts_root,
)
from pantaray_agents.schema.agent.action_message import ActionUserMessageInput

from .store_support import NOW, USER, execute, seed_suggestion


def _add(db: Path, todo_id: str, suggestion_id: str, answer: str, files: str) -> None:
    seed_suggestion(db, suggestion_id, "message_only")
    execute(
        db,
        f"""
        UPDATE agent_suggestions SET answer = '{answer}', artifacts_json = '{files}'
          WHERE suggestion_id = '{suggestion_id}';
        INSERT INTO todo_suggestion_appends(suggestion_id, user_id, todo_id, notify,
          created_at) VALUES ('{suggestion_id}', '{USER}', '{todo_id}', 1, '{NOW.now}');
        """,
    )


def _messages(db: Path) -> list[tuple[str, dict[str, object], str]]:
    with closing(sqlite3.connect(db)) as connection:
        rows = connection.execute(
            "SELECT action_id, user_message_json, user_request_text "
            "FROM agent_action_steps WHERE step_type = 'user_request' "
            "ORDER BY created_at, step_id"
        ).fetchall()
    return [(str(a), json.loads(m), str(t)) for a, m, t in rows]


def test_each_added_suggestion_reaches_the_next_message_once_with_its_files(
    db: Path,
) -> None:
    todo = create_todo_item(
        user_id=USER,
        client_todo_id="c-1",
        project_id=None,
        organization_id=None,
        text="Reply to the venue",
        starts_on="2026-11-11",
        due=None,
        clock=NOW,
    )
    assert not isinstance(todo, str) and hasattr(todo, "todo_id")
    folder = resolve_suggestion_artifacts_root(
        db_path=db, user_id=USER, suggestion_id="s-moved"
    )
    folder.mkdir(parents=True)
    (folder / "reply.md").write_text("New date: Friday\n")
    # A name near the file system's 255-byte limit copies too.
    long_name = "あ" * 80 + ".md"
    (folder / long_name).write_text("Notes\n")
    _add(
        db,
        todo.todo_id,
        "s-moved",
        "The venue moved it to Friday.",
        f'["reply.md", "{long_name}"]',
    )
    entry = read_todo(user_id=USER, todo_id=todo.todo_id)
    assert entry is not None

    # The user answers it before the TODO started: its conversation opens.
    assert pickup.start_with_reply(user_id=USER, entry=entry, content="OK") is None

    [(action_id, first, first_text)] = _messages(db)
    assert first["added_suggestions"] == [
        {
            "text": "The venue moved it to Friday.",
            "files": ["suggestion/s-moved/reply.md", f"suggestion/s-moved/{long_name}"],
        }
    ]
    assert "The venue moved it to Friday." in first_text
    copy = (
        resolve_action_storage_paths(
            db_path=db, user_id=USER, action_id=action_id
        ).workspace
        / "suggestion/s-moved/reply.md"
    )
    assert copy.read_text() == "New date: Friday\n"

    # The Action edits its copy; the next message carries only what came since.
    copy.write_text("Edited\n")
    _add(db, todo.todo_id, "s-confirmed", "The venue confirmed.", "[]")
    with closing(sqlite3.connect(db)) as connection:
        (run_id,) = connection.execute(
            "SELECT process_id FROM processes WHERE action_id = ?", (action_id,)
        ).fetchone()
    # A resent message is the same message, whatever it was handed.
    for message_id in ("m-2", "m-2"):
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

    [(_, second, _)] = _messages(db)[1:]
    assert second["added_suggestions"] == [
        {"text": "The venue confirmed.", "files": []}
    ]

    # Withdrawn before a run took it in, its news goes with the next message.
    with closing(sqlite3.connect(db)) as connection:
        (step_id,) = connection.execute(
            "SELECT step_id FROM agent_action_steps WHERE user_message_id = 'm-2'"
        ).fetchone()
    withdraw_action_message(user_id=USER, action_id=action_id, step_id=step_id)
    for message_id in ("m-3", "m-4"):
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
    third, fourth = (message for _, message, _ in _messages(db)[1:])
    assert third["added_suggestions"] == [{"text": "The venue confirmed.", "files": []}]
    assert fourth["added_suggestions"] == []
    assert copy.read_text() == "Edited\n"

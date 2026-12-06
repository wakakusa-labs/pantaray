from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.storage.migrations import (
    load_default_migrations as load_all_migrations,
)

from .support import (
    _insert_user,
    _migrations_before,
    _migrations_through,
    apply_migrations,
)

MIGRATION_NAME = "0171_user_hooks_todo_origin.sql"
BUSY_TIMEOUT_MS = 1_000
_COLUMNS = """user_id, hook_id, origin_action_id, target_action_id, organization_id,
    project_id, trigger_json, until, message, enabled, version, next_fire_at,
    last_message_id, last_result, failure_count, stopped_reason, title,
    listening_since"""


def test_the_rebuild_keeps_every_hook_and_what_hangs_on_it(tmp_path: Path) -> None:
    # Catches a rebuild that drops a column's values, cascades the watches of
    # the old table away, or lets a hook belong to both a conversation and a
    # TODO, to neither, or a TODO's hook name a conversation of its own.
    db_path = tmp_path / "runtime.db"
    migrations = load_all_migrations()
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=_migrations_before(migrations, MIGRATION_NAME),
    )
    with closing(sqlite3.connect(db_path)) as connection, connection:
        _insert_user(connection, "user-1")
        connection.executescript(
            """
            INSERT INTO agent_actions(action_id, user_id, initial_user_message_id,
              execution_target_json, status, final_output, prompt_name,
              prompt_version, created_at, updated_at)
            VALUES ('a-1', 'user-1', 'm-1', '{"kind":"scratch"}', 'success', 'done',
              'p', '1', 'T', 'T');
            INSERT INTO user_hooks(user_id, hook_id, origin_action_id,
              target_action_id, trigger_json, until, message, enabled, version,
              next_fire_at, last_message_id, last_result, failure_count)
            VALUES ('user-1', 'task.here', 'a-1', 'a-1', '{"every":"hour"}',
              '2026-12-31T00:00:00Z', 'Check the build.', 0, 3,
              '2026-11-21T10:00:00Z', 'm-2', 'failed', 1);
            INSERT INTO user_hooks(user_id, hook_id, origin_action_id,
              trigger_json, message, title, stopped_reason)
            VALUES ('user-1', 'task.new', 'a-1', '{"on":"activity"}', 'Take notes.',
              'Meeting notes', 'turn_failed');
            INSERT INTO activity_hook_watches(user_id, hook_id, version, watched_from)
            VALUES ('user-1', 'task.new', 1, 'T');
            """
        )
        before = connection.execute(
            f"SELECT {_COLUMNS} FROM user_hooks ORDER BY hook_id"
        ).fetchall()

    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=_migrations_through(migrations, MIGRATION_NAME),
    )

    with closing(sqlite3.connect(db_path)) as connection, connection:
        assert (
            connection.execute(
                f"SELECT {_COLUMNS} FROM user_hooks ORDER BY hook_id"
            ).fetchall()
            == before
        )
        assert connection.execute(
            "SELECT hook_id FROM activity_hook_watches"
        ).fetchall() == [("task.new",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        connection.execute(
            """INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
                 suggestion_id, created_at)
               VALUES ('t-1', 'user-1', 'Ship it', 'ai', 'suggestion', 's-1', 'T')"""
        )
        # Both origins, neither, or a TODO's hook naming a conversation of its own.
        for origin_action_id, origin_todo_id, target in (
            ("a-1", "t-1", None),
            (None, None, None),
            (None, "t-1", "a-1"),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    """INSERT INTO user_hooks(user_id, hook_id, origin_action_id,
                         origin_todo_id, target_action_id, trigger_json, message)
                       VALUES ('user-1', 'task.x', ?, ?, ?, '{}', 'X')""",
                    (origin_action_id, origin_todo_id, target),
                )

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

MIGRATION_NAME = "0174_todo_goal_words_or_target.sql"
BUSY_TIMEOUT_MS = 1_000
_INSERT_GOAL = """
    INSERT INTO todo_goals(project_id, user_id, text, target_quantity, unit,
      deadline, set_at) VALUES (?, 'user-1', ?, ?, ?, ?, 'T')
"""


def test_the_rebuild_keeps_every_goal_and_takes_words_or_a_whole_target_by_any_date(
    tmp_path: Path,
) -> None:
    # Catches a rebuild that drops a goal, loses the change counter's triggers,
    # lets a goal with neither words nor a target, or half a target, in, or
    # still demands a deadline.
    db_path = tmp_path / "runtime.db"
    migrations = load_all_migrations()
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=_migrations_before(migrations, MIGRATION_NAME),
    )
    with closing(sqlite3.connect(db_path)) as connection, connection:
        _insert_user(connection, "user-1")
        for project_id in ("p-1", "p-2", "p-3"):
            connection.execute(
                "INSERT INTO workspace_projects(project_id, user_id, display_name, "
                "created_at, updated_at) VALUES (?, 'user-1', ?, 'T', 'T')",
                (project_id, project_id),
            )
        connection.execute(_INSERT_GOAL, ("p-1", "Sales", 3e8, "円", "2026-12-31"))
        before = connection.execute("SELECT * FROM todo_goals").fetchall()

    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=_migrations_through(migrations, MIGRATION_NAME),
    )

    with closing(sqlite3.connect(db_path)) as connection, connection:
        assert connection.execute("SELECT * FROM todo_goals").fetchall() == before
        (revision,) = connection.execute(
            "SELECT revision FROM todo_revisions WHERE user_id = 'user-1'"
        ).fetchone()
        connection.execute(_INSERT_GOAL, ("p-2", "Win new clients", None, None, None))
        connection.execute(_INSERT_GOAL, ("p-3", None, 10, "件", "2026-12-31"))
        assert connection.execute(
            "SELECT revision FROM todo_revisions WHERE user_id = 'user-1'"
        ).fetchone() == (revision + 2,)
        connection.execute("DELETE FROM todo_goals WHERE project_id = 'p-3'")
        for text, quantity, unit in (
            (None, None, None),
            ("Sales", 10, None),
            ("Sales", None, "円"),
            ("", None, None),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    _INSERT_GOAL, ("p-3", text, quantity, unit, "2026-12-31")
                )
        assert connection.execute(
            "SELECT revision FROM todo_revisions WHERE user_id = 'user-1'"
        ).fetchone() == (revision + 3,)

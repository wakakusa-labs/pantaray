from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from pantaray_agents.local_runtime.storage.migrations import load_default_migrations
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)

from .support import (
    _insert_user,
    apply_migrations,
)

USER_ID = "user-1"
NOW = "2026-09-07T00:00:00Z"


def test_upgrade_admits_the_memory_process_kind(tmp_path: Path) -> None:
    path = tmp_path / "runtime.sqlite3"
    apply_migrations(path, 1000, load_default_migrations())

    with closing(sqlite3.connect(path)) as connection:
        configure_connection(connection, 1000)
        _insert_user(connection, USER_ID)
        connection.execute(
            """
            INSERT INTO processes(
                process_id, user_id, kind, status, started_at, updated_at,
                heartbeat_at, next_event_seq
            ) VALUES ('process-memory', ?, 'memory', 'enqueued', ?, ?, ?, 1)
            """,
            (USER_ID, NOW, NOW, NOW),
        )
        connection.commit()
        assert connection.execute(
            "SELECT kind FROM processes WHERE process_id = 'process-memory'"
        ).fetchone() == ("memory",)

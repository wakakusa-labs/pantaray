from __future__ import annotations

import sqlite3
from pathlib import Path

from pantaray_agents.local_runtime.storage.migrations import (
    apply_migrations,
    load_default_migrations,
)

BUSY_TIMEOUT_MS = 1_000


def _apply_full_schema(db_path: Path) -> None:
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=load_default_migrations(),
    )


def test_every_foreign_key_targets_a_table_that_exists(tmp_path: Path) -> None:
    """SQLite rewrites foreign keys on ALTER TABLE ... RENAME TO.

    A migration that renames a table aside and drops it leaves every table that
    referenced it pointing at the dropped name. The reference stays invisible
    until a row is inserted, and then the startup PRAGMA foreign_key_check
    fails and the local runtime cannot boot.
    """
    db_path = tmp_path / "runtime.db"
    _apply_full_schema(db_path)

    with sqlite3.connect(db_path) as connection:
        table_names = tuple(
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        )
        dangling = tuple(
            (table_name, str(row[2]))
            for table_name in table_names
            for row in connection.execute(f'PRAGMA foreign_key_list("{table_name}")')
            if str(row[2]) not in table_names
        )

    assert dangling == ()

from __future__ import annotations

import sqlite3
from pathlib import Path

from .support import (
    apply_migrations,
    load_default_migrations,
)

MIGRATION_NAME = "0070_memory_revision_profile_brief.sql"


def test_memory_revision_profile_brief_migration_adds_revision_owned_brief(
    tmp_path: Path,
) -> None:
    migrations = load_default_migrations()
    migration_index = next(
        index
        for index, migration in enumerate(migrations)
        if migration.name == MIGRATION_NAME
    )
    migrations_through_profile_brief = migrations[: migration_index + 1]
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=migrations_through_profile_brief,
    )

    with sqlite3.connect(db_path) as connection:
        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(memory_revisions)")
        }

    assert "profile_brief" in columns

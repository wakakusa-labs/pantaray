from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.storage.migrations import (
    MigrationError,
)

from .support import (
    LATEST_LOCAL_RUNTIME_SCHEMA_VERSION,
    apply_migrations,
    load_default_migrations,
)

BUSY_TIMEOUT_MS = 1_000


def test_newer_schema_version_is_rejected_without_database_mutation(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    migrations = load_default_migrations()
    newer_version = LATEST_LOCAL_RUNTIME_SCHEMA_VERSION + 1
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=migrations,
    )
    with sqlite3.connect(db_path) as connection:
        with connection:
            connection.execute(
                """
                UPDATE schema_versions
                SET current_version = ?, migration_name = ?
                WHERE component = 'local_runtime'
                """,
                (newer_version, f"{newer_version:04d}_newer_build.sql"),
            )
        state_before = connection.execute(
            """
            SELECT current_version, migration_name, checksum
            FROM schema_versions
            WHERE component = 'local_runtime'
            """
        ).fetchone()
        journal_count_before = _scalar(
            connection,
            "SELECT COUNT(*) FROM migration_journal",
        )

    with pytest.raises(MigrationError, match="newer than migration plan tip"):
        apply_migrations(
            db_path=db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            migrations=migrations,
        )

    with sqlite3.connect(db_path) as connection:
        state_after = connection.execute(
            """
            SELECT current_version, migration_name, checksum
            FROM schema_versions
            WHERE component = 'local_runtime'
            """
        ).fetchone()
        journal_count_after = _scalar(
            connection,
            "SELECT COUNT(*) FROM migration_journal",
        )
    assert state_after == state_before
    assert journal_count_after == journal_count_before


def _scalar(connection: sqlite3.Connection, sql: str) -> object:
    row = connection.execute(sql).fetchone()
    assert row is not None
    return row[0]

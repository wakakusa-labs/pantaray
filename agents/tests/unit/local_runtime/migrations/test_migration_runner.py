from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.runtime.local_runtime_generation_cutover import (
    LOCAL_RUNTIME_RESET_VERSION,
)
from pantaray_agents.local_runtime.storage.migrations import (
    MigrationError,
    load_default_migrations,
)
from pantaray_agents.local_runtime.storage.migrations import runner as migration_runner

from .support import _migrations_before, apply_migrations

REBUILD_MIGRATION = "0113_local_embedding_profile.sql"
BUSY_TIMEOUT_MS = 1_000


def test_the_baseline_is_the_last_version_the_startup_reset_deletes() -> None:
    # A store between the reset version and a later baseline would be neither
    # deleted at startup nor upgradable, so the app could not start on it.
    assert load_default_migrations()[0].version == LOCAL_RUNTIME_RESET_VERSION - 1


def test_an_interrupted_migration_rolls_back_and_applies_on_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "runtime.db"
    migrations = load_default_migrations()
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=_migrations_before(migrations, REBUILD_MIGRATION),
    )
    migration = next(item for item in migrations if item.name == REBUILD_MIGRATION)
    original_execute = migration_runner.execute_sql_statements

    def interrupt_after_first_statement(
        connection: sqlite3.Connection,
        statements: tuple[str, ...],
    ) -> None:
        connection.execute(statements[0])
        raise RuntimeError("simulated interruption")

    monkeypatch.setattr(
        migration_runner, "execute_sql_statements", interrupt_after_first_statement
    )
    with pytest.raises(MigrationError):
        apply_migrations(
            db_path=db_path, busy_timeout_ms=BUSY_TIMEOUT_MS, migrations=(migration,)
        )

    with sqlite3.connect(db_path) as connection:
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        version = connection.execute(
            "SELECT current_version FROM schema_versions WHERE component = 'local_runtime'"
        ).fetchone()
        journal = connection.execute(
            "SELECT status FROM migration_journal WHERE migration_name = ?",
            (REBUILD_MIGRATION,),
        ).fetchall()
    assert "memory_embedding_generations_local_profile" not in tables
    assert version == (migration.version - 1,)
    assert journal == [("failed",)]

    monkeypatch.setattr(migration_runner, "execute_sql_statements", original_execute)
    apply_migrations(
        db_path=db_path, busy_timeout_ms=BUSY_TIMEOUT_MS, migrations=(migration,)
    )
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT current_version FROM schema_versions WHERE component = 'local_runtime'"
        ).fetchone() == (migration.version,)

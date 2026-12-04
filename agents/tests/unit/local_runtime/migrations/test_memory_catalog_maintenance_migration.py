from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.storage.migrations import (
    MigrationError,
)
from pantaray_agents.local_runtime.storage.migrations import runner as migration_runner

from .support import (
    _migrations_through,
    apply_migrations,
    load_default_migrations,
)

PREVIOUS_MIGRATION = "0063_optional_insight_update_provenance.sql"
BUSY_TIMEOUT_MS = 1_000


def test_memory_catalog_maintenance_rolls_back_an_interrupted_script(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "runtime.db"
    migrations = load_default_migrations()
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=_migrations_through(migrations, PREVIOUS_MIGRATION),
    )
    migration = next(item for item in migrations if item.version == 64)
    original_execute = migration_runner.execute_sql_statements

    def interrupt_after_rename(
        connection: sqlite3.Connection,
        statements: tuple[str, ...],
    ) -> None:
        connection.execute(statements[0])
        raise RuntimeError("simulated interruption")

    monkeypatch.setattr(
        migration_runner,
        "execute_sql_statements",
        interrupt_after_rename,
    )
    with pytest.raises(MigrationError):
        apply_migrations(
            db_path=db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            migrations=(migration,),
        )

    with sqlite3.connect(db_path) as connection:
        table_names = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        schema_version = connection.execute(
            "SELECT current_version FROM schema_versions WHERE component = 'local_runtime'"
        ).fetchone()
    assert "memory_repair_queue" in table_names
    assert "memory_repair_queue_v0063" not in table_names
    assert schema_version == (63,)

    monkeypatch.setattr(
        migration_runner,
        "execute_sql_statements",
        original_execute,
    )
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=(migration,),
    )

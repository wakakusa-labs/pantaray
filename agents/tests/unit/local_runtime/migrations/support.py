from __future__ import annotations

import sqlite3

from pantaray_agents.local_runtime.storage.migrations import (
    MigrationSpec,
    _configure_connection,
    apply_migrations,
)

__all__ = [
    "_configure_connection",
    "_insert_user",
    "_migrations_before",
    "_migrations_through",
    "apply_migrations",
]


def _migration_index_by_name(
    migrations: tuple[MigrationSpec, ...],
    migration_name: str,
) -> int:
    for index, migration in enumerate(migrations):
        if migration.name == migration_name:
            return index
    raise AssertionError(f"Migration not found: {migration_name}")


def _migrations_before(
    migrations: tuple[MigrationSpec, ...],
    migration_name: str,
) -> tuple[MigrationSpec, ...]:
    return migrations[: _migration_index_by_name(migrations, migration_name)]


def _migrations_through(
    migrations: tuple[MigrationSpec, ...],
    migration_name: str,
) -> tuple[MigrationSpec, ...]:
    return migrations[: _migration_index_by_name(migrations, migration_name) + 1]


def _insert_user(connection: sqlite3.Connection, user_id: str) -> None:
    connection.execute(
        """
        INSERT INTO users(
            user_id,
            ui_language,
            created_at,
            updated_at
        ) VALUES (?, 'ja', '2026-03-23T00:00:00Z', '2026-03-23T00:00:00Z')
        """,
        (user_id,),
    )

from __future__ import annotations

import sqlite3

from pantaray_agents.local_runtime.storage.migrations import (
    MigrationSpec,
    _configure_connection,
    apply_migrations,
)
from pantaray_agents.local_runtime.storage.migrations import (
    load_default_migrations as _load_default_migrations,
)

_PRE_RESET_SCHEMA_VERSION = 88

__all__ = [
    "LATEST_LOCAL_RUNTIME_SCHEMA_VERSION",
    "LATEST_LOCAL_RUNTIME_MIGRATION_NAME",
    "_configure_connection",
    "_insert_user",
    "_migrations_before",
    "_migrations_through",
    "apply_migrations",
    "load_default_migrations",
]


def load_default_migrations() -> tuple[MigrationSpec, ...]:
    return tuple(
        migration
        for migration in _load_default_migrations()
        if migration.version <= _PRE_RESET_SCHEMA_VERSION
    )


_DEFAULT_MIGRATIONS = load_default_migrations()
LATEST_LOCAL_RUNTIME_SCHEMA_VERSION = _DEFAULT_MIGRATIONS[-1].version
LATEST_LOCAL_RUNTIME_MIGRATION_NAME = _DEFAULT_MIGRATIONS[-1].name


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

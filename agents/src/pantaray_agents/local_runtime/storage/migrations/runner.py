from __future__ import annotations

import logging
import sqlite3
import uuid
from pathlib import Path

from pantaray_agents import __version__ as APP_VERSION

from ..transactions import immediate_transaction
from .connection import configure_connection, ensure_meta_tables
from .constants import (
    FOREIGN_KEY_CHECK_QUERY,
    INTEGRITY_CHECK_OK,
    INTEGRITY_CHECK_QUERY,
    JOURNAL_STATUS_COMPLETED,
    JOURNAL_STATUS_FAILED,
    JOURNAL_STATUS_RUNNING,
    MIGRATION_COMPONENT_LOCAL_RUNTIME,
)
from .memory_search_indexes import apply_memory_search_indexes_migration
from .source_records_memory import apply_source_records_memory_migration
from .specs import MigrationError, MigrationSpec
from .sql_script import (
    PreparedSqlScript,
    SqlScriptContractError,
    execute_sql_statements,
    prepare_sql_script,
)
from .workspace_folders_in_projects import apply_workspace_folders_in_projects_migration

logger = logging.getLogger(__name__)
INTERRUPTED_MIGRATION_ERROR = "Interrupted before completion; superseded by retry"


def apply_migrations(
    db_path: Path,
    busy_timeout_ms: int,
    migrations: tuple[MigrationSpec, ...],
) -> None:
    _validate_busy_timeout(busy_timeout_ms)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        configure_connection(connection=connection, busy_timeout_ms=busy_timeout_ms)
        ensure_meta_tables(connection)
        _validate_current_schema_version(
            connection=connection,
            migrations=migrations,
        )
        for migration in migrations:
            _apply_single_migration(connection=connection, migration=migration)


def verify_database_integrity(db_path: Path, busy_timeout_ms: int) -> None:
    _validate_busy_timeout(busy_timeout_ms)
    with sqlite3.connect(db_path) as connection:
        configure_connection(connection=connection, busy_timeout_ms=busy_timeout_ms)
        integrity_rows = connection.execute(INTEGRITY_CHECK_QUERY).fetchall()
        if not integrity_rows:
            raise MigrationError("PRAGMA integrity_check returned no rows")
        first_result = str(integrity_rows[0][0])
        if first_result != INTEGRITY_CHECK_OK:
            raise MigrationError(f"SQLite integrity check failed: {first_result}")
        fk_rows = connection.execute(FOREIGN_KEY_CHECK_QUERY).fetchall()
        if fk_rows:
            raise MigrationError(
                f"SQLite foreign_key_check detected {len(fk_rows)} violation(s)"
            )


def _validate_busy_timeout(busy_timeout_ms: int) -> None:
    if busy_timeout_ms <= 0:
        raise MigrationError("LOCAL_DB_BUSY_TIMEOUT_MS must be a positive integer")


def _load_applied_schema_state(
    connection: sqlite3.Connection,
) -> tuple[int, str, str] | None:
    row = connection.execute(
        """
        SELECT current_version, migration_name, checksum
        FROM schema_versions
        WHERE component = ?
        """,
        (MIGRATION_COMPONENT_LOCAL_RUNTIME,),
    ).fetchone()
    if row is None:
        return None
    return int(row[0]), str(row[1]), str(row[2])


def _apply_single_migration(
    connection: sqlite3.Connection, migration: MigrationSpec
) -> None:
    try:
        prepared_script = prepare_sql_script(migration.sql)
    except SqlScriptContractError as exc:
        raise MigrationError(
            f"Invalid transaction contract in migration {migration.name}"
        ) from exc
    applied_state = _load_applied_schema_state(connection)
    if applied_state is not None:
        applied_version, _applied_name, applied_checksum = applied_state
        if applied_version > migration.version:
            return
        if applied_version == migration.version:
            if applied_checksum != migration.checksum_sha256:
                raise MigrationError(
                    "Schema checksum mismatch for version "
                    f"{migration.version}: expected {migration.checksum_sha256}, got {applied_checksum}"
                )
            return
        from_version = applied_version
    else:
        from_version = 0

    run_id = str(uuid.uuid4())
    connection.execute(
        """
        UPDATE migration_journal
        SET completed_at = COALESCE(
                completed_at,
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            ),
            status = ?,
            error_message = COALESCE(error_message, ?)
        WHERE migration_name = ?
          AND component = ?
          AND status = ?
        """,
        (
            JOURNAL_STATUS_FAILED,
            INTERRUPTED_MIGRATION_ERROR,
            migration.name,
            MIGRATION_COMPONENT_LOCAL_RUNTIME,
            JOURNAL_STATUS_RUNNING,
        ),
    )
    connection.execute(
        """
        INSERT INTO migration_journal(
            migration_run_id,
            migration_name,
            component,
            from_version,
            to_version,
            started_at,
            status,
            app_version,
            checksum
        ) VALUES (?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ?, ?, ?)
        """,
        (
            run_id,
            migration.name,
            MIGRATION_COMPONENT_LOCAL_RUNTIME,
            from_version,
            migration.version,
            JOURNAL_STATUS_RUNNING,
            APP_VERSION,
            migration.checksum_sha256,
        ),
    )
    connection.commit()

    try:
        _set_foreign_keys_for_migration(
            connection=connection,
            enabled=not prepared_script.requires_foreign_keys_disabled,
        )
        with immediate_transaction(connection):
            _execute_migration(
                connection=connection,
                migration=migration,
                prepared_script=prepared_script,
            )
            connection.execute(
                """
                INSERT INTO schema_versions(
                    schema_version_id,
                    component,
                    current_version,
                    applied_at,
                    app_version,
                    migration_name,
                    checksum
                ) VALUES (?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ?, ?, ?)
                ON CONFLICT(component) DO UPDATE SET
                    schema_version_id = excluded.schema_version_id,
                    current_version = excluded.current_version,
                    applied_at = excluded.applied_at,
                    app_version = excluded.app_version,
                    migration_name = excluded.migration_name,
                    checksum = excluded.checksum
                """,
                (
                    str(uuid.uuid4()),
                    MIGRATION_COMPONENT_LOCAL_RUNTIME,
                    migration.version,
                    APP_VERSION,
                    migration.name,
                    migration.checksum_sha256,
                ),
            )
            connection.execute(
                """
                UPDATE migration_journal
                SET completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    status = ?
                WHERE migration_run_id = ?
                """,
                (JOURNAL_STATUS_COMPLETED, run_id),
            )
    except Exception as exc:  # noqa: BLE001 - transaction boundary must roll back all migration failures
        _set_foreign_keys_for_migration(connection=connection, enabled=True)
        with connection:
            connection.execute(
                """
                UPDATE migration_journal
                SET completed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                    status = ?,
                    error_message = ?
                WHERE migration_run_id = ?
                """,
                (JOURNAL_STATUS_FAILED, str(exc), run_id),
            )
        if isinstance(exc, MigrationError):
            raise
        raise MigrationError(f"Failed to apply migration {migration.name}") from exc
    _set_foreign_keys_for_migration(connection=connection, enabled=True)

    logger.info("Applied local runtime migration: %s", migration.name)


def _execute_migration(
    connection: sqlite3.Connection,
    migration: MigrationSpec,
    prepared_script: PreparedSqlScript,
) -> None:
    if migration.version == 118:
        apply_source_records_memory_migration(
            connection, migration_statements=prepared_script.statements
        )
        return
    if migration.version == 125:
        apply_workspace_folders_in_projects_migration(connection)
        return
    if migration.version == 132:
        apply_memory_search_indexes_migration(
            connection, migration_statements=prepared_script.statements
        )
        return
    execute_sql_statements(connection, prepared_script.statements)


def _set_foreign_keys_for_migration(
    *,
    connection: sqlite3.Connection,
    enabled: bool,
) -> None:
    connection.execute(f"PRAGMA foreign_keys = {'ON' if enabled else 'OFF'}")
    row = connection.execute("PRAGMA foreign_keys").fetchone()
    expected = 1 if enabled else 0
    if row is None or int(row[0]) != expected:
        state = "enabled" if enabled else "disabled"
        raise MigrationError(f"SQLite foreign keys could not be {state}")


def _validate_current_schema_version(
    *,
    connection: sqlite3.Connection,
    migrations: tuple[MigrationSpec, ...],
) -> None:
    applied_state = _load_applied_schema_state(connection)
    if applied_state is None:
        return
    applied_version, migration_name, _applied_checksum = applied_state
    known_versions = frozenset(migration.version for migration in migrations)
    if not known_versions:
        raise MigrationError(
            "Migration plan must not be empty for an existing database"
        )
    if applied_version in known_versions:
        return
    plan_start = min(known_versions)
    if applied_version < plan_start:
        return
    plan_tip = max(known_versions)
    if applied_version > plan_tip:
        raise MigrationError(
            "Local runtime schema version "
            f"{applied_version} ({migration_name}) is newer than migration "
            f"plan tip {plan_tip}; refusing to start"
        )
    raise MigrationError(
        "Local runtime schema version "
        f"{applied_version} ({migration_name}) is not recognized by this build"
    )

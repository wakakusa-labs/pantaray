from __future__ import annotations

import sqlite3
from pathlib import Path

from .support import (
    _configure_connection,
    apply_migrations,
    load_default_migrations,
)


def test_apply_migration_0030_allows_command_audit_without_approval_session(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )

    with sqlite3.connect(db_path) as connection:
        _configure_connection(connection, busy_timeout_ms=1_000)
        table_sql = connection.execute(
            """
            SELECT sql
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'command_invocation_audits'
            """
        ).fetchone()

    assert table_sql is not None
    assert "approval_session_id TEXT NOT NULL" not in str(table_sql[0])
    assert "approval_session_id TEXT" in str(table_sql[0])

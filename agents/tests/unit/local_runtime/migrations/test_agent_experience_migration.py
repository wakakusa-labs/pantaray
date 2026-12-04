from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from .support import (
    _configure_connection,
    _insert_user,
    apply_migrations,
    load_default_migrations,
)

BUSY_TIMEOUT_MS = 1_000


def test_agent_experience_migration_keeps_constraints_closed(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=load_default_migrations(),
    )
    with sqlite3.connect(db_path) as connection:
        _configure_connection(connection, BUSY_TIMEOUT_MS)
        _insert_user(connection, "user-1")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO memory_nodes(
                    user_id, node_id, source_type, source_record_id, lifecycle,
                    integrity, current_revision_id, created_at, updated_at
                ) VALUES (
                    'user-1', 'node-invalid', 'unknown', 'invalid',
                    'preparing', 'healthy', NULL,
                    '2026-08-09T00:00:00Z', '2026-08-09T00:00:00Z'
                )
                """
            )

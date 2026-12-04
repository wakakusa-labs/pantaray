from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.storage.migrations import load_default_migrations

from ..migrated_db import prepare_test_database
from .support import _configure_connection, _insert_user

BUSY_TIMEOUT_MS = 1_000


def test_memory_nodes_reject_an_unknown_source_type(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, BUSY_TIMEOUT_MS, load_default_migrations())
    with sqlite3.connect(db_path) as connection:
        _configure_connection(connection, BUSY_TIMEOUT_MS)
        _insert_user(connection, "user-1")
        with pytest.raises(sqlite3.IntegrityError, match="source_type IN"):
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

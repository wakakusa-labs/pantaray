from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.storage.migrations import load_default_migrations

from ..migrated_db import prepare_test_database


def test_tool_runtime_resources_reject_sockets(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, 1_000, load_default_migrations())

    with sqlite3.connect(db_path) as connection:
        with pytest.raises(
            sqlite3.IntegrityError,
            match="socket resources are outside the current local runtime transport scope",
        ):
            connection.execute(
                """
                INSERT INTO tool_runtime_resources(
                    resource_id,
                    execution_session_id,
                    tool_invocation_id,
                    action_id,
                    resource_kind,
                    status,
                    pid,
                    pgid,
                    process_start_signature,
                    resource_path,
                    created_at,
                    updated_at,
                    cleaned_at,
                    cleanup_error,
                    cleanup_attempts
                ) VALUES (
                    'socket-resource-1',
                    'execution-session-1',
                    NULL,
                    'action-1',
                    'socket',
                    'active',
                    NULL,
                    NULL,
                    NULL,
                    '/tmp/socket',
                    '2026-03-23T00:00:00Z',
                    '2026-03-23T00:00:00Z',
                    NULL,
                    NULL,
                    0
                )
                """
            )

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from .support import (
    apply_migrations,
    load_default_migrations,
)


def test_apply_migrations_rejects_socket_tool_runtime_resources(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"

    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )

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

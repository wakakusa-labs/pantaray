from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.storage.migrations import load_default_migrations

from ..migrated_db import prepare_test_database
from .support import _configure_connection

TIMESTAMP = "2026-03-23T00:00:00Z"


def test_manifest_tables_enforce_unique_action_and_root_scope(
    tmp_path: Path,
) -> None:
    with _connection(tmp_path) as connection:
        _insert_runtime_graph(connection, action_id="action-1")
        _insert_runtime_graph(connection, action_id="action-2")
        _insert_workspace_manifest(connection, action_id="action-1")

        with pytest.raises(
            sqlite3.IntegrityError, match=r"workspace_manifests\.action_id"
        ):
            _insert_workspace_manifest(
                connection,
                manifest_id="manifest-duplicate-action",
                action_id="action-1",
            )

        _insert_workspace_manifest(
            connection,
            manifest_id="manifest-2",
            action_id="action-2",
        )
        _insert_manifest_root(connection)

        with pytest.raises(
            sqlite3.IntegrityError, match=r"workspace_manifest_roots\.manifest_id"
        ):
            _insert_manifest_root(connection, root_id="root-duplicate-path")
        with pytest.raises(sqlite3.IntegrityError, match="source_type IN"):
            _insert_manifest_root(
                connection,
                root_id="root-invalid-source",
                source_type="workspace",
                canonical_real_path="/tmp/invalid",
            )


def test_manifest_and_file_references_follow_action_lifecycle(
    tmp_path: Path,
) -> None:
    with _connection(tmp_path) as connection:
        _insert_runtime_graph(connection, action_id="action-1")
        _insert_workspace_manifest(connection, action_id="action-1")
        _insert_manifest_root(connection)
        _insert_file_reference(connection)
        _insert_approval_session(connection, status="approved_once")

        with pytest.raises(sqlite3.IntegrityError, match=r"file_references\.action_id"):
            _insert_file_reference(
                connection,
                file_reference_id="file-reference-duplicate",
            )

        connection.execute(
            "DELETE FROM tool_invocations WHERE invocation_id = 'invocation-1'"
        )
        assert _fetchone(
            connection,
            "SELECT tool_invocation_id FROM file_references WHERE file_reference_id = 'file-reference-1'",
        ) == (None,)
        assert _fetchone(
            connection,
            "SELECT tool_invocation_id FROM approval_sessions WHERE approval_session_id = 'approval-1'",
        ) == (None,)
        assert _fetchone(
            connection,
            "SELECT execution_session_id FROM workspace_manifests WHERE manifest_id = 'manifest-1'",
        ) == ("execution-session-1",)

        connection.execute(
            "DELETE FROM execution_sessions WHERE execution_session_id = 'execution-session-1'"
        )
        assert _fetchone(
            connection,
            "SELECT execution_session_id FROM workspace_manifests WHERE manifest_id = 'manifest-1'",
        ) == (None,)
        assert _count(connection, "file_references") == 1

        connection.execute("DELETE FROM agent_actions WHERE action_id = 'action-1'")
        assert _count(connection, "workspace_manifests") == 0
        assert _count(connection, "file_references") == 0
        assert _count(connection, "approval_sessions") == 0


def test_approval_sessions_reject_persisted_status_after_cutover(
    tmp_path: Path,
) -> None:
    with _connection(tmp_path) as connection:
        _insert_runtime_graph(connection, action_id="action-1")

        with pytest.raises(sqlite3.IntegrityError, match="status IN"):
            _insert_approval_session(connection, status="approved_and_persisted")


def _connection(tmp_path: Path) -> sqlite3.Connection:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, 1_000, load_default_migrations())
    connection = sqlite3.connect(db_path)
    _configure_connection(connection, busy_timeout_ms=1_000)
    return connection


def _insert_runtime_graph(connection: sqlite3.Connection, *, action_id: str) -> None:
    suffix = action_id.rsplit("-", 1)[-1]
    suggestion_id = f"suggestion-{action_id}"
    connection.execute(
        """
        INSERT OR IGNORE INTO users(user_id, ui_language, created_at, updated_at)
        VALUES ('user-1', 'ja', ?, ?)
        """,
        (TIMESTAMP, TIMESTAMP),
    )
    connection.execute(
        """
        INSERT INTO agent_suggestions(
            suggestion_id, user_id, status, created_at, updated_at
        ) VALUES (?, 'user-1', 'processing', ?, ?)
        """,
        (suggestion_id, TIMESTAMP, TIMESTAMP),
    )
    connection.execute(
        """
        INSERT INTO agent_actions(
            action_id, user_id, suggestion_id, initial_user_message_id,
            status, execution_target_json, final_output, prompt_name,
            prompt_version, created_at, updated_at
        ) VALUES (
            ?, 'user-1', ?, ?, 'processing', '{"kind":"scratch"}', '',
            'action/executing', '1.0', ?, ?
        )
        """,
        (action_id, suggestion_id, f"message-{action_id}", TIMESTAMP, TIMESTAMP),
    )
    connection.execute(
        """
        INSERT OR IGNORE INTO tool_definitions(
            tool_id, tool_name, tool_description, category, risk_level,
            input_schema_json, is_enabled, version, created_at, updated_at,
            intent_class, required_capabilities_json, timeout_ms, llm_guide_json
        ) VALUES (
            'apply_patch', 'apply_patch', 'Apply patch', 'edit', 'medium',
            '{}', 1, '1', ?, ?, 'surgical_edit', '[]', 1000, '{}'
        )
        """,
        (TIMESTAMP, TIMESTAMP),
    )
    connection.execute(
        """
        INSERT INTO execution_sessions(
            execution_session_id, user_id, action_id, exec_mode, cwd_path,
            action_temp_dir, app_runtime_python, network_policy,
            capability_snapshot_json, status, started_at
        ) VALUES (
            ?, 'user-1', ?, 'workspace_command',
            '/tmp/repo', '/tmp/action-temp', '/tmp/python', 'disabled',
            '[]', 'running', ?
        )
        """,
        (f"execution-session-{suffix}", action_id, TIMESTAMP),
    )
    connection.execute(
        """
        INSERT INTO tool_invocations(
            invocation_id, user_id, action_id, tool_id, manifest_id,
            execution_session_id, intent_class, command_summary_json, started_at,
            completed_at, status
        ) VALUES (
            ?, 'user-1', ?, 'apply_patch', NULL, ?, 'surgical_edit',
            '{"summary_kind":"apply_patch","target_paths":[]}', ?, ?, 'completed'
        )
        """,
        (
            f"invocation-{suffix}",
            action_id,
            f"execution-session-{suffix}",
            TIMESTAMP,
            TIMESTAMP,
        ),
    )


def _insert_workspace_manifest(
    connection: sqlite3.Connection,
    *,
    action_id: str,
    manifest_id: str = "manifest-1",
) -> None:
    connection.execute(
        """
        INSERT INTO workspace_manifests(
            manifest_id, user_id, action_id, execution_session_id,
            scratch_root_path, created_at, status
        ) VALUES (?, 'user-1', ?, 'execution-session-1', '/tmp/scratch-root', ?, 'ready')
        """,
        (manifest_id, action_id, TIMESTAMP),
    )


def _insert_manifest_root(
    connection: sqlite3.Connection,
    *,
    root_id: str = "root-1",
    source_type: str = "folder",
    canonical_real_path: str = "/tmp/repo",
) -> None:
    connection.execute(
        """
        INSERT INTO workspace_manifest_roots(
            root_id, manifest_id, source_type, source_id, display_name,
            canonical_real_path, real_path, can_read, can_apply_patch,
            can_process_read, can_process_write, created_at
        ) VALUES (?, 'manifest-1', ?, 'workspace-folder-1', 'repo', ?, ?, 1, 1, 1, 1, ?)
        """,
        (root_id, source_type, canonical_real_path, canonical_real_path, TIMESTAMP),
    )


def _insert_file_reference(
    connection: sqlite3.Connection,
    *,
    file_reference_id: str = "file-reference-1",
) -> None:
    connection.execute(
        """
        INSERT INTO file_references(
            file_reference_id, user_id, action_id, manifest_id, root_id,
            tool_invocation_id, local_path, canonical_local_path, created_at
        ) VALUES (
            ?, 'user-1', 'action-1', 'manifest-1', 'root-1',
            'invocation-1', '/tmp/repo/src/app.py', '/tmp/repo/src/app.py', ?
        )
        """,
        (file_reference_id, TIMESTAMP),
    )


def _insert_approval_session(connection: sqlite3.Connection, *, status: str) -> None:
    connection.execute(
        """
        INSERT INTO approval_sessions(
            approval_session_id, user_id, action_id, manifest_id,
            tool_request_id, tool_invocation_id, tool_id, intent_class,
            approval_source, status, approved_capabilities_json,
            command_summary_json, requested_at, decided_at, created_at
        ) VALUES (
            'approval-1', 'user-1', 'action-1', NULL, 'request-1', 'invocation-1',
            'apply_patch', 'surgical_edit', 'prompt', ?, '{}', '{}', ?, ?, ?
        )
        """,
        (status, TIMESTAMP, TIMESTAMP, TIMESTAMP),
    )


def _fetchone(connection: sqlite3.Connection, sql: str) -> tuple[object, ...]:
    row = connection.execute(sql).fetchone()
    assert row is not None
    return tuple(row)


def _count(connection: sqlite3.Connection, table_name: str) -> int:
    row = _fetchone(connection, f"SELECT COUNT(*) FROM {table_name}")
    return int(row[0])

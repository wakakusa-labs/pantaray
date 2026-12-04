from __future__ import annotations

import sqlite3
from pathlib import Path

from .support import (
    _configure_connection,
    _insert_user,
    apply_migrations,
    load_default_migrations,
)


def test_approval_sessions_accept_interrupted_status_after_cutover(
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
        with connection:
            _insert_action_header(connection)
            connection.execute(
                """
                INSERT INTO approval_sessions(
                    approval_session_id,
                    user_id,
                    action_id,
                    manifest_id,
                    tool_request_id,
                    tool_id,
                    intent_class,
                    approval_source,
                    status,
                    approved_capabilities_json,
                    command_summary_json,
                    requested_at,
                    decided_at,
                    created_at
                ) VALUES (
                    'approval-1',
                    'user-1',
                    'action-1',
                    NULL,
                    'request-1',
                    'apply_patch',
                    'surgical_edit',
                    'prompt',
                    'interrupted',
                    '{}',
                    '{}',
                    '2026-03-22T00:00:00Z',
                    '2026-03-22T00:00:00Z',
                    '2026-03-22T00:00:00Z'
                )
                """
            )
            count = connection.execute(
                "SELECT COUNT(*) FROM approval_sessions"
            ).fetchone()[0]

    assert count == 1


def _insert_action_header(connection: sqlite3.Connection) -> None:
    _insert_user(connection, "user-1")
    connection.execute(
        """
        INSERT INTO agent_suggestions(
            suggestion_id,
            user_id,
            status,
            answer,
            prompt_name,
            prompt_version,
            has_suggestion,
            interaction_contract,
            created_at,
            updated_at
        ) VALUES (
            'suggestion-1',
            'user-1',
            'success',
            'answer',
            'suggestion',
            '1.0',
            1,
            'action_offer',
            '2026-03-22T00:00:00Z',
            '2026-03-22T00:00:00Z'
        )
        """
    )
    action_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(agent_actions)")
    }
    if "initial_user_message_id" in action_columns:
        connection.execute(
            """
            INSERT INTO agent_actions(
                action_id, user_id, suggestion_id, initial_user_message_id,
                status, execution_target_json, final_output, prompt_name,
                prompt_version, created_at, updated_at
            ) VALUES (
                'action-1', 'user-1', 'suggestion-1', 'message-action-1',
                'processing', '{"kind":"scratch"}', '', 'action/executing',
                '1.0', '2026-03-22T00:00:00Z', '2026-03-22T00:00:00Z'
            )
            """
        )
    else:
        connection.execute(
            """
            INSERT INTO agent_actions(
                action_id, user_id, suggestion_id, status, final_output,
                prompt_name, prompt_version, created_at, updated_at
            ) VALUES (
                'action-1', 'user-1', 'suggestion-1', 'processing', '',
                'action/executing', '1.0', '2026-03-22T00:00:00Z',
                '2026-03-22T00:00:00Z'
            )
            """
        )

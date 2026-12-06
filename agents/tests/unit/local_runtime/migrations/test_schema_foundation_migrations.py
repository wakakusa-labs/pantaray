from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import get_args

from pantaray_agents.local_runtime.runtime.job_claim import PROCESS_RUNTIME_STATUS
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations

from ..migrated_db import prepare_test_database
from .support import _configure_connection, _insert_user


def test_long_term_current_state_survives_source_insight_deletion(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, 1_000, load_default_migrations())

    with sqlite3.connect(db_path) as connection:
        _configure_connection(connection, busy_timeout_ms=1_000)
        with connection:
            _insert_user(connection, "user-1")
            connection.execute(
                """
                INSERT INTO agent_suggestions(
                    suggestion_id,
                    user_id,
                    status,
                    answer,
                    prompt_text,
                    response_text,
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
                    'prompt',
                    'response',
                    'prompt',
                    'v1',
                    1,
                    'action_offer',
                    '2026-03-24T00:00:00Z',
                    '2026-03-24T00:00:00Z'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO agent_insights(
                    insight_id,
                    user_id,
                    suggestion_id,
                    status,
                    short_term_insight_data,
                    facts,
                    prompt_text,
                    response_text,
                    prompt_name,
                    prompt_version,
                    created_at,
                    updated_at
                ) VALUES (
                    'source-insight-1',
                    'user-1',
                    'suggestion-1',
                    'success',
                    'short',
                    'facts',
                    'prompt',
                    'response',
                    'insight',
                    '1.0',
                    '2026-03-24T00:00:00Z',
                    '2026-03-24T00:00:00Z'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO agent_long_term_insight_state(
                    user_id,
                    source_insight_id,
                    source_run_id,
                    storage_path,
                    sha256,
                    insight_profile_brief,
                    created_at,
                    updated_at
                ) VALUES (
                    'user-1',
                    'source-insight-1',
                    'run-1',
                    'users/user-1/insights/long_term.md',
                    'sha-1',
                    'long-term brief',
                    '2026-03-24T00:00:00Z',
                    '2026-03-24T00:00:00Z'
                )
                """
            )
            connection.execute(
                "DELETE FROM agent_insights WHERE insight_id = 'source-insight-1'"
            )
            state_row = connection.execute(
                """
                SELECT source_insight_id, storage_path, insight_profile_brief
                FROM agent_long_term_insight_state
                WHERE user_id = 'user-1'
                """
            ).fetchone()

    assert state_row == (
        "source-insight-1",
        "users/user-1/insights/long_term.md",
        "long-term brief",
    )


def test_a_retried_step_may_repeat_its_resolution_keys(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, 1_000, load_default_migrations())

    with sqlite3.connect(db_path) as connection:
        _configure_connection(connection, busy_timeout_ms=1_000)
        with connection:
            _insert_user(connection, "user-1")
            connection.execute(
                """
                INSERT INTO agent_suggestions(
                    suggestion_id,
                    user_id,
                    status,
                    answer,
                    prompt_text,
                    response_text,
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
                    'prompt',
                    'response',
                    'prompt',
                    'v1',
                    1,
                    'action_offer',
                    '2026-03-24T00:00:00Z',
                    '2026-03-24T00:00:00Z'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO agent_actions(
                    action_id,
                    user_id,
                    suggestion_id,
                    initial_user_message_id,
                    status,
                    execution_target_json,
                    final_output,
                    prompt_name,
                    prompt_version,
                    created_at,
                    updated_at
                ) VALUES (
                    'action-1',
                    'user-1',
                    'suggestion-1',
                    'message-action-1',
                    'processing',
                    '{"kind":"scratch"}',
                    '',
                    'action/executing',
                    '1.0',
                    '2026-03-24T00:00:01Z',
                    '2026-03-24T00:00:01Z'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO agent_action_steps(
                    step_id,
                    action_id,
                    user_id,
                    step_number,
                    local_step_number,
                    short_step_id,
                    step_type,
                    step_name,
                    status,
                    goal_handle,
                    retry_count,
                    prompt_tokens,
                    completion_tokens,
                    created_at
                ) VALUES (
                    'step-1',
                    'action-1',
                    'user-1',
                    1,
                    1,
                    'S-1-THINK',
                    'llm_output',
                    'supervisor_think',
                    'success',
                    'S',
                    0,
                    0,
                    0,
                    '2026-03-24T00:00:02Z'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO agent_action_steps(
                    step_id,
                    action_id,
                    user_id,
                    step_number,
                    local_step_number,
                    short_step_id,
                    step_type,
                    step_name,
                    status,
                    goal_handle,
                    retry_count,
                    prompt_tokens,
                    completion_tokens,
                    created_at
                ) VALUES (
                    'step-2',
                    'action-1',
                    'user-1',
                    1,
                    1,
                    'S-1-THINK',
                    'llm_output',
                    'supervisor_think',
                    'error',
                    'S',
                    1,
                    0,
                    0,
                    '2026-03-24T00:00:03Z'
                )
                """
            )

        count_row = connection.execute(
            """
            SELECT COUNT(*)
            FROM agent_action_steps
            WHERE action_id = 'action-1'
              AND step_number = 1
              AND short_step_id = 'S-1-THINK'
            """
        ).fetchone()

    assert count_row is not None
    assert int(count_row[0]) == 2


def test_processes_accept_every_runtime_status(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, 1_000, load_default_migrations())

    with sqlite3.connect(db_path) as connection:
        _configure_connection(connection, busy_timeout_ms=1_000)
        _insert_user(connection, "user-1")
        for status in get_args(PROCESS_RUNTIME_STATUS):
            connection.execute(
                """
                INSERT INTO processes(
                    process_id, user_id, kind, status, started_at, updated_at,
                    heartbeat_at, next_event_seq
                ) VALUES (?, 'user-1', 'insight', ?, '2026-03-24T00:00:00Z',
                          '2026-03-24T00:00:00Z', '2026-03-24T00:00:00Z', 1)
                """,
                (f"process-{status}", status),
            )

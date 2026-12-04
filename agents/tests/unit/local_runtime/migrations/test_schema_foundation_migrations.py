from __future__ import annotations

import sqlite3
from pathlib import Path

from .support import (
    _configure_connection,
    _insert_user,
    apply_migrations,
    load_default_migrations,
)


def test_apply_migrations_creates_core_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"

    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )

    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

    assert "schema_versions" in tables
    assert "migration_journal" in tables
    assert "runtime_recovery_runs" in tables
    assert "job_payloads" in tables
    assert "processes" in tables
    assert "jobs" in tables
    assert "agent_suggestions" in tables
    assert "agent_actions" in tables
    assert "agent_action_steps" in tables
    assert "agent_process_events" in tables
    assert "agent_suggestion_history" in tables
    assert "activity_logs" in tables
    assert "activity_summaries" in tables
    assert "agent_suggestion_critics" in tables
    assert "action_desires" in tables
    assert "action_check_items" in tables
    assert "action_goals" in tables
    assert "action_requirements" in tables
    assert "action_completed_goals" in tables
    assert "allowed_roots" not in tables
    assert "workspaces" not in tables
    assert "execution_sessions" in tables
    assert "tool_definitions" in tables
    assert "tool_invocations" in tables
    assert "tool_outputs" in tables
    assert "tool_redactions" in tables
    assert "agent_insights" in tables
    assert "agent_insight_update_runs" in tables
    assert "agent_long_term_insight_state" in tables
    assert "agent_facts" in tables
    assert "agent_fact_structuring_runs" in tables
    assert "memory_artifacts" in tables
    assert "memory_artifact_files" in tables
    assert "memory_artifact_blocks" in tables
    assert "memory_artifact_blocks_fts" in tables
    assert "scheduler_jobs" in tables
    assert "scheduler_job_runs" in tables
    assert "capability_grants" in tables
    assert "approval_preferences" in tables
    assert "approval_sessions" in tables
    assert "artifact_manifest" not in tables
    assert "file_references" in tables
    assert "retention_jobs" in tables
    assert "fts_jobs" in tables
    assert "import_runs" in tables
    assert "import_run_sources" in tables
    assert "feature_readiness" not in tables

    with sqlite3.connect(db_path) as conn:
        activity_log_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(activity_logs)")
        }
        activity_summary_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(activity_summaries)")
        }

    assert "prompt_text" in activity_log_columns
    assert "response_text" not in activity_log_columns
    assert "prompt_text" in activity_summary_columns
    assert "response_text" not in activity_summary_columns
    assert "fact_followup_fact_id" not in activity_summary_columns
    assert "fact_followup_enqueued_at" not in activity_summary_columns


def test_latest_schema_uses_local_paths_instead_of_virtual_paths(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"

    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )

    with sqlite3.connect(db_path) as connection:
        workspace_folder_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(workspace_folders)")
        }
        workspace_manifest_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(workspace_manifests)")
        }
        workspace_root_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(workspace_manifest_roots)")
        }
        file_reference_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(file_references)")
        }

    assert "virtual_slug" not in workspace_folder_columns
    assert "virtual_root_path" not in workspace_manifest_columns
    assert "workspace_manifest_mounts" not in _table_names(db_path)
    assert "virtual_name" not in workspace_root_columns
    assert "virtual_path" not in workspace_root_columns
    assert {"real_path", "canonical_real_path"} <= workspace_root_columns
    assert "virtual_path" not in file_reference_columns
    assert {"local_path", "canonical_local_path"} <= file_reference_columns


def _table_names(db_path: Path) -> set[str]:
    with sqlite3.connect(db_path) as connection:
        return {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }


def test_fact_structuring_runs_are_independent_append_only_run_logs(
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
            _insert_user(connection, "user-1")
            connection.execute(
                """
                INSERT INTO agent_fact_structuring_runs(
                    fact_run_id,
                    user_id,
                    fact_id,
                    status,
                    prompt_name,
                    prompt_version,
                    created_at,
                    updated_at
                ) VALUES (
                    'run-1',
                    'user-1',
                    'fact-1',
                    'error',
                    'fact_structuring',
                    '1.0',
                    '2026-03-24T00:00:00Z',
                    '2026-03-24T00:00:00Z'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO agent_fact_structuring_runs(
                    fact_run_id,
                    user_id,
                    fact_id,
                    status,
                    prompt_name,
                    prompt_version,
                    created_at,
                    updated_at
                ) VALUES (
                    'run-2',
                    'user-1',
                    'fact-1',
                    'success',
                    'fact_structuring',
                    '1.0',
                    '2026-03-24T00:10:00Z',
                    '2026-03-24T00:10:00Z'
                )
                """
            )
            count = connection.execute(
                """
                SELECT COUNT(*)
                FROM agent_fact_structuring_runs
                WHERE fact_id = 'fact-1'
                """
            ).fetchone()

    assert count == (2,)


def test_long_term_current_state_survives_source_insight_deletion(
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


def test_agent_run_logs_do_not_depend_on_current_state_tables(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )

    with sqlite3.connect(db_path) as connection:
        insight_update_columns = {
            row[1]: row
            for row in connection.execute(
                "PRAGMA table_info(agent_insight_update_runs)"
            )
        }
        insight_update_step_columns = {
            row[1]: row
            for row in connection.execute(
                "PRAGMA table_info(agent_insight_update_run_steps)"
            )
        }
        insight_update_foreign_tables = {
            row[2]
            for row in connection.execute(
                "PRAGMA foreign_key_list(agent_insight_update_runs)"
            )
        }
        insight_update_step_foreign_tables = {
            row[2]
            for row in connection.execute(
                "PRAGMA foreign_key_list(agent_insight_update_run_steps)"
            )
        }
        fact_columns = {
            row[1]: row
            for row in connection.execute(
                "PRAGMA table_info(agent_fact_structuring_runs)"
            )
        }
        fact_step_columns = {
            row[1]: row
            for row in connection.execute(
                "PRAGMA table_info(agent_fact_structuring_run_steps)"
            )
        }
        fact_foreign_tables = {
            row[2]
            for row in connection.execute(
                "PRAGMA foreign_key_list(agent_fact_structuring_runs)"
            )
        }
        fact_step_foreign_tables = {
            row[2]
            for row in connection.execute(
                "PRAGMA foreign_key_list(agent_fact_structuring_run_steps)"
            )
        }
        long_term_state_foreign_tables = {
            row[2]
            for row in connection.execute(
                "PRAGMA foreign_key_list(agent_long_term_insight_state)"
            )
        }
        long_term_state_columns = {
            row[1]: row
            for row in connection.execute(
                "PRAGMA table_info(agent_long_term_insight_state)"
            )
        }

    assert insight_update_columns["insight_id"][3] == 0
    assert long_term_state_columns["source_insight_id"][3] == 0
    assert {"prompt_text", "response_text", "patch_text"}.isdisjoint(
        insight_update_columns
    )
    assert {
        "llm_prompt_text",
        "llm_response_text",
        "tool_name",
        "tool_input_json",
        "tool_output_json",
        "error_code",
        "error_message",
    } <= set(insight_update_step_columns)
    assert {"prompt_text", "response_text", "patch_text"}.isdisjoint(
        insight_update_step_columns
    )
    assert {"prompt_text", "response_text", "patch_text"}.isdisjoint(fact_columns)
    assert {
        "llm_prompt_text",
        "llm_response_text",
        "tool_name",
        "tool_input_json",
        "tool_output_json",
        "error_code",
        "error_message",
    } <= set(fact_step_columns)
    assert {"prompt_text", "response_text", "patch_text"}.isdisjoint(fact_step_columns)
    assert "agent_insights" not in insight_update_foreign_tables
    assert insight_update_step_foreign_tables == {"agent_insight_update_runs"}
    assert "agent_facts" not in fact_foreign_tables
    assert fact_step_foreign_tables == {"agent_fact_structuring_runs"}
    assert "agent_insights" not in long_term_state_foreign_tables


def test_apply_migrations_keeps_suggestion_reaction_as_text_domain(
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
                    user_reaction,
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
                    'ignored',
                    '2026-03-24T00:00:00Z',
                    '2026-03-24T00:00:00Z'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO agent_suggestion_history(
                    suggestion_id,
                    user_id,
                    suggestion_created_at,
                    suggestion_updated_at,
                    suggestion_status,
                    has_suggestion,
                    answer,
                    interaction_contract,
                    user_reaction,
                    action_request_payload_present,
                    last_sequence
                ) VALUES (
                    'suggestion-1',
                    'user-1',
                    '2026-03-24T00:00:00Z',
                    '2026-03-24T00:00:00Z',
                    'success',
                    1,
                    'answer',
                    'action_offer',
                    'legacy_future_value',
                    0,
                    1
                )
                """
            )
        suggestion_reaction = connection.execute(
            """
            SELECT user_reaction
            FROM agent_suggestions
            WHERE suggestion_id = 'suggestion-1'
            """
        ).fetchone()
        history_reaction = connection.execute(
            """
            SELECT user_reaction
            FROM agent_suggestion_history
            WHERE suggestion_id = 'suggestion-1'
            """
        ).fetchone()

    assert suggestion_reaction == ("ignored",)
    assert history_reaction == ("legacy_future_value",)


def test_apply_migrations_allows_duplicate_action_step_resolution_keys(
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


def test_apply_migrations_genericizes_process_status_constraint(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"

    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=1_000,
        migrations=load_default_migrations(),
    )

    with sqlite3.connect(db_path) as connection:
        ddl_row = connection.execute(
            """
            SELECT sql
            FROM sqlite_master
            WHERE type = 'table' AND name = 'processes'
            """
        ).fetchone()

    assert ddl_row is not None
    ddl = str(ddl_row[0])
    assert "'success'" in ddl
    assert "'error'" in ddl
    assert "'abandoned'" in ddl

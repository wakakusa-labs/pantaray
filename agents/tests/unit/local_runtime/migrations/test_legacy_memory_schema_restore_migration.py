from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.storage.migrations import (
    MigrationError,
)

from .support import (
    LATEST_LOCAL_RUNTIME_MIGRATION_NAME,
    LATEST_LOCAL_RUNTIME_SCHEMA_VERSION,
    _configure_connection,
    _insert_user,
    apply_migrations,
    load_default_migrations,
)

BUSY_TIMEOUT_MS = 1_000

LEGACY_AGENT_INSIGHTS_COLUMNS = {
    "insight_id",
    "user_id",
    "suggestion_id",
    "action_id",
    "insight_update_id",
    "status",
    "short_term_insight_data",
    "facts",
    "insight_profile_brief",
    "thinking",
    "error",
    "prompt_text",
    "response_text",
    "prompt_name",
    "prompt_version",
    "long_term_insight_storage_path",
    "long_term_insight_sha256",
    "created_at",
    "updated_at",
}

LEGACY_AGENT_FACTS_COLUMNS = {
    "fact_id",
    "user_id",
    "status",
    "facts_profile_brief",
    "error",
    "prompt_text",
    "response_text",
    "llm_output",
    "prompt_name",
    "prompt_version",
    "source_insight_ids",
    "structured_fact_storage_path",
    "structured_fact_sha256",
    "created_at",
    "updated_at",
}

LEGACY_RUN_STEP_COLUMNS = {
    "step_number",
    "step_kind",
    "status",
    "llm_prompt_text",
    "llm_response_text",
    "thinking",
    "tool_name",
    "tool_input_json",
    "tool_output_json",
    "error_code",
    "error_message",
    "created_at",
}


def test_restore_migration_is_harmless_on_fresh_database(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"

    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=load_default_migrations(),
    )

    with sqlite3.connect(db_path) as connection:
        _configure_connection(connection, busy_timeout_ms=BUSY_TIMEOUT_MS)
        _assert_legacy_memory_schema(connection)
        _assert_schema_version(
            connection,
            LATEST_LOCAL_RUNTIME_MIGRATION_NAME,
            LATEST_LOCAL_RUNTIME_SCHEMA_VERSION,
        )
        assert not _table_exists(connection, "agent_insights_v2_retired")
        _assert_agent_insights_fts_accepts_legacy_rows(connection)


def test_newer_schema_version_is_rejected_without_database_mutation(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    migrations = load_default_migrations()
    newer_version = LATEST_LOCAL_RUNTIME_SCHEMA_VERSION + 1
    apply_migrations(
        db_path=db_path,
        busy_timeout_ms=BUSY_TIMEOUT_MS,
        migrations=migrations,
    )
    with sqlite3.connect(db_path) as connection:
        with connection:
            connection.execute(
                """
                UPDATE schema_versions
                SET current_version = ?, migration_name = ?
                WHERE component = 'local_runtime'
                """,
                (newer_version, f"{newer_version:04d}_newer_build.sql"),
            )
        state_before = connection.execute(
            """
            SELECT current_version, migration_name, checksum
            FROM schema_versions
            WHERE component = 'local_runtime'
            """
        ).fetchone()
        journal_count_before = _scalar(
            connection,
            "SELECT COUNT(*) FROM migration_journal",
        )

    with pytest.raises(MigrationError, match="newer than migration plan tip"):
        apply_migrations(
            db_path=db_path,
            busy_timeout_ms=BUSY_TIMEOUT_MS,
            migrations=migrations,
        )

    with sqlite3.connect(db_path) as connection:
        state_after = connection.execute(
            """
            SELECT current_version, migration_name, checksum
            FROM schema_versions
            WHERE component = 'local_runtime'
            """
        ).fetchone()
        journal_count_after = _scalar(
            connection,
            "SELECT COUNT(*) FROM migration_journal",
        )
    assert state_after == state_before
    assert journal_count_after == journal_count_before


def _assert_legacy_memory_schema(connection: sqlite3.Connection) -> None:
    assert LEGACY_AGENT_INSIGHTS_COLUMNS <= _columns(connection, "agent_insights")
    assert LEGACY_AGENT_FACTS_COLUMNS <= _columns(connection, "agent_facts")
    assert {"insight_update_id"} | LEGACY_RUN_STEP_COLUMNS <= _columns(
        connection,
        "agent_insight_update_run_steps",
    )
    assert {"fact_run_id"} | LEGACY_RUN_STEP_COLUMNS <= _columns(
        connection,
        "agent_fact_structuring_run_steps",
    )
    assert _table_exists(connection, "agent_insight_update_runs")
    assert _table_exists(connection, "agent_fact_structuring_runs")
    assert _table_exists(connection, "memory_search_agent_insights_fts")


def _assert_agent_insights_fts_accepts_legacy_rows(
    connection: sqlite3.Connection,
) -> None:
    with connection:
        _insert_user(connection, "user-fts")
        _insert_suggestion(connection, user_id="user-fts", suggestion_id="sug-fts")
        _insert_action(
            connection,
            user_id="user-fts",
            suggestion_id="sug-fts",
            action_id="act-fts",
        )
        connection.execute(
            """
            INSERT INTO agent_insights(
                insight_id,
                user_id,
                suggestion_id,
                action_id,
                insight_update_id,
                status,
                short_term_insight_data,
                facts,
                insight_profile_brief,
                prompt_name,
                prompt_version,
                long_term_insight_storage_path,
                long_term_insight_sha256,
                created_at,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, 'success', ?, 'facts', ?, 'prompt', 'v1', ?, ?, ?, ?)
            """,
            (
                "ins-fts",
                "user-fts",
                "sug-fts",
                "act-fts",
                "upd-fts",
                "restore needle",
                "brief",
                "users/user-fts/insights/long_term.md",
                "sha-fts",
                "2026-07-06T00:00:00Z",
                "2026-07-06T00:00:00Z",
            ),
        )
    assert (
        _scalar(
            connection,
            "SELECT COUNT(*) FROM memory_search_agent_insights_fts WHERE memory_search_agent_insights_fts MATCH 'needle'",
        )
        == 1
    )


def _insert_suggestion(
    connection: sqlite3.Connection,
    *,
    user_id: str = "user-1",
    suggestion_id: str = "sug-1",
) -> None:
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
        ) VALUES (?, ?, 'success', 'answer', 'prompt', 'v1', 1, 'action_offer', ?, ?)
        """,
        (
            suggestion_id,
            user_id,
            "2026-07-06T00:00:00Z",
            "2026-07-06T00:00:00Z",
        ),
    )


def _insert_action(
    connection: sqlite3.Connection,
    *,
    user_id: str = "user-1",
    suggestion_id: str = "sug-1",
    action_id: str = "act-1",
) -> None:
    if "initial_user_message_id" in _columns(connection, "agent_actions"):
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
                ?, ?, ?, ?, 'success', '{"kind":"scratch"}', 'output',
                'prompt', 'v1', ?, ?
            )
            """,
            (
                action_id,
                user_id,
                suggestion_id,
                f"message-{action_id}",
                "2026-07-06T00:00:00Z",
                "2026-07-06T00:00:00Z",
            ),
        )
    else:
        connection.execute(
            """
            INSERT INTO agent_actions(
                action_id,
                user_id,
                suggestion_id,
                status,
                final_output,
                prompt_name,
                prompt_version,
                created_at,
                updated_at
            ) VALUES (?, ?, ?, 'success', 'output', 'prompt', 'v1', ?, ?)
            """,
            (
                action_id,
                user_id,
                suggestion_id,
                "2026-07-06T00:00:00Z",
                "2026-07-06T00:00:00Z",
            ),
        )
    connection.execute(
        """
        UPDATE agent_suggestions
        SET action_command_id = ?
        WHERE user_id = ? AND suggestion_id = ?
        """,
        (f"message-{action_id}", user_id, suggestion_id),
    )


def _assert_schema_version(
    connection: sqlite3.Connection,
    migration_name: str,
    version: int,
) -> None:
    row = connection.execute(
        """
        SELECT current_version, migration_name
        FROM schema_versions
        WHERE component = 'local_runtime'
        """
    ).fetchone()
    assert row == (version, migration_name)


def _columns(connection: sqlite3.Connection, table_name: str) -> set[str]:
    return {
        str(row[1]) for row in connection.execute(f"PRAGMA table_info({table_name})")
    }


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    return (
        connection.execute(
            """
            SELECT 1
            FROM sqlite_master
            WHERE type = 'table' AND name = ?
            """,
            (table_name,),
        ).fetchone()
        is not None
    )


def _scalar(connection: sqlite3.Connection, sql: str) -> object:
    row = connection.execute(sql).fetchone()
    assert row is not None
    return row[0]

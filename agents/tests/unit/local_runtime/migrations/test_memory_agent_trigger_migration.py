from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.storage.migrations import (
    MigrationError,
    apply_migrations,
)
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)

from .support import load_default_migrations

BUSY_TIMEOUT_MS = 1_000
USER_ID = "user-1"


def _apply_through_79(db_path: Path) -> None:
    migrations = tuple(
        migration for migration in load_default_migrations() if migration.version <= 79
    )
    apply_migrations(db_path, BUSY_TIMEOUT_MS, migrations)


def _insert_user(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        INSERT INTO users(user_id, ui_language, created_at, updated_at)
        VALUES (?, 'ja', '2026-08-16T00:00:00Z', '2026-08-16T00:00:00Z')
        """,
        (USER_ID,),
    )


def _summary_payload(job_id: str, process_id: str, summary_id: str) -> dict[str, str]:
    return {
        "job_id": job_id,
        "process_id": process_id,
        "summary_id": summary_id,
        "user_id": USER_ID,
        "enqueued_at": "2026-08-16T01:00:00Z",
        "summary_type": "1h",
        "period_start": "2026-08-16T00:00:00Z",
        "period_end": "2026-08-16T01:00:00Z",
    }


def _insert_summary_job(
    connection: sqlite3.Connection, payload: dict[str, str]
) -> None:
    """A queued summary job as the retired summary enqueue wrote it."""
    at = payload["enqueued_at"]
    connection.execute(
        """INSERT INTO processes(process_id, user_id, kind, status, started_at,
               updated_at, heartbeat_at, next_event_seq)
           VALUES (?, ?, 'activity_summary', 'enqueued', ?, ?, ?, 1)""",
        (payload["process_id"], USER_ID, at, at, at),
    )
    connection.execute(
        """INSERT INTO jobs(job_id, user_id, job_type, process_id, status,
               attempt, scheduled_at, logical_key)
           VALUES (?, ?, 'summarize_activity', ?, 'queued', 0, ?, ?)""",
        (payload["job_id"], USER_ID, payload["process_id"], at, payload["summary_id"]),
    )
    connection.execute(
        "INSERT INTO job_payloads(job_id, payload_json) VALUES (?, ?)",
        (payload["job_id"], json.dumps(payload)),
    )


def test_migration_cuts_over_inflight_summary_state_without_backfill(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    _apply_through_79(db_path)
    payload = _summary_payload("job-summary", "process-summary", "summary-processing")
    with sqlite3.connect(db_path) as connection:
        configure_connection(connection, BUSY_TIMEOUT_MS)
        with connection:
            _insert_user(connection)
            connection.execute(
                """
                INSERT INTO activity_summaries(
                    summary_id, user_id, summary_type, period_start, period_end,
                    summary, status, prompt_name, prompt_version, source_ids,
                    created_at, updated_at
                ) VALUES (?, ?, '1h', ?, ?, '', 'processing',
                          'activity_summary', '1.0', '[]', ?, ?)
                """,
                (
                    payload["summary_id"],
                    USER_ID,
                    payload["period_start"],
                    payload["period_end"],
                    payload["enqueued_at"],
                    payload["enqueued_at"],
                ),
            )
            _insert_summary_job(connection, payload)
            connection.execute(
                "UPDATE jobs SET status = 'running', attempt = 1 WHERE job_id = ?",
                (payload["job_id"],),
            )
            connection.execute(
                "UPDATE processes SET status = 'running' WHERE process_id = ?",
                (payload["process_id"],),
            )
            connection.execute(
                """
                INSERT INTO job_attempts(
                    attempt_id, job_id, attempt_number, started_at, status
                ) VALUES ('attempt-summary', ?, 1, ?, 'running')
                """,
                (payload["job_id"], payload["enqueued_at"]),
            )
            connection.execute(
                """
                INSERT INTO scheduler_jobs(job_name, job_kind, status)
                VALUES ('activity_summary_1h', 'activity_summary', 'active')
                """
            )
            connection.execute(
                """
                INSERT INTO scheduler_job_runs(
                    run_id, job_name, logical_window_start, logical_window_end,
                    status, attempt, enqueued_at, started_at
                ) VALUES ('scheduler-run', 'activity_summary_1h', ?, ?,
                          'running', 1, ?, ?)
                """,
                (
                    payload["period_start"],
                    payload["period_end"],
                    payload["enqueued_at"],
                    payload["enqueued_at"],
                ),
            )
            connection.execute(
                """
                INSERT INTO activity_summaries(
                    summary_id, user_id, summary_type, period_start, period_end,
                    summary, status, prompt_name, prompt_version, source_ids,
                    created_at, updated_at
                ) VALUES ('summary-old', ?, '1h', ?, ?, 'old', 'success',
                          'activity_summary', '1.0', '["log-old"]', ?, ?)
                """,
                (
                    USER_ID,
                    "2026-08-15T23:00:00Z",
                    "2026-08-16T00:00:00Z",
                    "2026-08-16T00:00:00Z",
                    "2026-08-16T00:00:00Z",
                ),
            )

    apply_migrations(db_path, BUSY_TIMEOUT_MS, load_default_migrations())

    with sqlite3.connect(db_path) as connection:
        summary_status = connection.execute(
            "SELECT status FROM activity_summaries WHERE summary_id = ?",
            (payload["summary_id"],),
        ).fetchone()
        job_status = connection.execute(
            "SELECT status FROM jobs WHERE job_id = ?", (payload["job_id"],)
        ).fetchone()
        process_status = connection.execute(
            "SELECT status FROM processes WHERE process_id = ?",
            (payload["process_id"],),
        ).fetchone()
        attempt_status = connection.execute(
            "SELECT status FROM job_attempts WHERE attempt_id = 'attempt-summary'"
        ).fetchone()
        scheduler_run = connection.execute(
            "SELECT status, error_code FROM scheduler_job_runs WHERE run_id = 'scheduler-run'"
        ).fetchone()
        trigger_count = connection.execute(
            "SELECT COUNT(*) FROM memory_agent_triggers"
        ).fetchone()

    assert summary_status == ("canceled",)
    assert job_status == ("canceled",)
    assert process_status == ("canceled",)
    assert attempt_status == ("canceled",)
    assert scheduler_run == ("skipped", "MEMORY_AGENT_TRIGGER_CUTOVER")
    assert trigger_count == (0,)


def test_migration_cancels_queued_summary_without_requiring_running_attempt(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    _apply_through_79(db_path)
    payload = _summary_payload(
        "job-summary-queued", "process-summary-queued", "summary-queued"
    )
    with sqlite3.connect(db_path) as connection:
        configure_connection(connection, BUSY_TIMEOUT_MS)
        with connection:
            _insert_user(connection)
            connection.execute(
                """
                INSERT INTO activity_summaries(
                    summary_id, user_id, summary_type, period_start, period_end,
                    summary, status, prompt_name, prompt_version, source_ids,
                    created_at, updated_at
                ) VALUES (?, ?, '1h', ?, ?, '', 'processing',
                          'activity_summary', '1.0', '[]', ?, ?)
                """,
                (
                    payload["summary_id"],
                    USER_ID,
                    payload["period_start"],
                    payload["period_end"],
                    payload["enqueued_at"],
                    payload["enqueued_at"],
                ),
            )
            _insert_summary_job(connection, payload)

    apply_migrations(db_path, BUSY_TIMEOUT_MS, load_default_migrations())

    with sqlite3.connect(db_path) as connection:
        summary_status = connection.execute(
            "SELECT status FROM activity_summaries WHERE summary_id = ?",
            (payload["summary_id"],),
        ).fetchone()
        job_status = connection.execute(
            "SELECT status FROM jobs WHERE job_id = ?", (payload["job_id"],)
        ).fetchone()
        process_status = connection.execute(
            "SELECT status FROM processes WHERE process_id = ?",
            (payload["process_id"],),
        ).fetchone()
        attempt_count = connection.execute(
            "SELECT COUNT(*) FROM job_attempts WHERE job_id = ?",
            (payload["job_id"],),
        ).fetchone()

    assert summary_status == ("canceled",)
    assert job_status == ("canceled",)
    assert process_status == ("canceled",)
    assert attempt_count == (0,)


def test_migration_rejects_active_job_without_active_owned_process(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    _apply_through_79(db_path)
    payload = _summary_payload("job-summary", "process-summary", "summary-processing")
    with sqlite3.connect(db_path) as connection:
        configure_connection(connection, BUSY_TIMEOUT_MS)
        with connection:
            _insert_user(connection)
            connection.execute(
                """
                INSERT INTO activity_summaries(
                    summary_id, user_id, summary_type, period_start, period_end,
                    summary, status, prompt_name, prompt_version, source_ids,
                    created_at, updated_at
                ) VALUES (?, ?, '1h', ?, ?, '', 'processing',
                          'activity_summary', '1.0', '[]', ?, ?)
                """,
                (
                    payload["summary_id"],
                    USER_ID,
                    payload["period_start"],
                    payload["period_end"],
                    payload["enqueued_at"],
                    payload["enqueued_at"],
                ),
            )
            _insert_summary_job(connection, payload)
            connection.execute(
                "UPDATE jobs SET status = 'running', attempt = 1 WHERE job_id = ?",
                (payload["job_id"],),
            )
            connection.execute(
                "UPDATE processes SET status = 'completed' WHERE process_id = ?",
                (payload["process_id"],),
            )
            connection.execute(
                """
                INSERT INTO job_attempts(
                    attempt_id, job_id, attempt_number, started_at, status
                ) VALUES ('attempt-summary', ?, 1, ?, 'running')
                """,
                (payload["job_id"], payload["enqueued_at"]),
            )

    with pytest.raises(
        MigrationError, match="active Activity Summary job has no active owned process"
    ):
        apply_migrations(db_path, BUSY_TIMEOUT_MS, load_default_migrations())

    with sqlite3.connect(db_path) as connection:
        version = connection.execute(
            "SELECT current_version FROM schema_versions WHERE component = 'local_runtime'"
        ).fetchone()
        summary_status = connection.execute(
            "SELECT status FROM activity_summaries WHERE summary_id = ?",
            (payload["summary_id"],),
        ).fetchone()
        attempt_status = connection.execute(
            "SELECT status FROM job_attempts WHERE job_id = ?",
            (payload["job_id"],),
        ).fetchone()

    assert version == (79,)
    assert summary_status == ("processing",)
    assert attempt_status == ("running",)


def test_migration_rolls_back_schema_and_cutover_together(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    _apply_through_79(db_path)
    with sqlite3.connect(db_path) as connection:
        with connection:
            _insert_user(connection)
            connection.execute(
                """INSERT INTO jobs(job_id, user_id, job_type, status, attempt,
                       scheduled_at)
                   VALUES ('job-without-process', ?, 'summarize_activity', 'queued',
                           0, '2026-08-16T01:00:00Z')""",
                (USER_ID,),
            )

    with pytest.raises(MigrationError, match="envelope is incomplete"):
        apply_migrations(db_path, BUSY_TIMEOUT_MS, load_default_migrations())

    with sqlite3.connect(db_path) as connection:
        version = connection.execute(
            "SELECT current_version FROM schema_versions WHERE component = 'local_runtime'"
        ).fetchone()
        trigger_table = connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'memory_agent_triggers'
            """
        ).fetchone()
        job = connection.execute(
            "SELECT status FROM jobs WHERE job_id = 'job-without-process'"
        ).fetchone()

    assert version == (79,)
    assert trigger_table is None
    assert job == ("queued",)

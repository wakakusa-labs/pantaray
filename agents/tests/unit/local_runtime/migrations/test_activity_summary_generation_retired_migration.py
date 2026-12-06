"""Summary work pending at the upgrade is settled; finished work stays."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pantaray_agents.local_runtime.storage.migrations import (
    load_default_migrations,
    repair_inflight_jobs_for_startup,
)

from .support import _insert_user, _migrations_before, apply_migrations

MIGRATION_NAME = "0165_retire_activity_summary_generation.sql"
USER = "user-1"
AT = "2026-12-03T10:05:00.000Z"


def _summary_job(
    connection: sqlite3.Connection, summary_id: str, job_status: str
) -> None:
    """A summary job as the retired enqueue and worker left it."""
    job_id = f"job-{summary_id}"
    process_id = f"process-{summary_id}"
    running = job_status == "running"
    process_status = {"running": "running", "completed": "success"}.get(
        job_status, "enqueued"
    )
    connection.execute(
        """INSERT INTO processes(process_id, user_id, kind, status, started_at,
               updated_at, heartbeat_at, current_job_id, next_event_seq)
           VALUES (?, ?, 'activity_summary', ?, ?, ?, ?, ?, 1)""",
        (process_id, USER, process_status, AT, AT, AT, job_id if running else None),
    )
    connection.execute(
        """INSERT INTO jobs(job_id, user_id, job_type, process_id, status,
               attempt, scheduled_at, logical_key)
           VALUES (?, ?, 'summarize_activity', ?, ?, ?, ?, ?)""",
        (job_id, USER, process_id, job_status, int(running), AT, summary_id),
    )
    payload = {
        "job_id": job_id,
        "process_id": process_id,
        "summary_id": summary_id,
        "user_id": USER,
        "enqueued_at": AT,
        "summary_type": "1h",
        "period_start": f"{summary_id}-start",
        "period_end": f"{summary_id}-end",
    }
    connection.execute(
        "INSERT INTO job_payloads(job_id, payload_json) VALUES (?, ?)",
        (job_id, json.dumps(payload)),
    )
    if running:
        connection.execute(
            """INSERT INTO job_attempts(attempt_id, job_id, attempt_number,
                   started_at, status)
               VALUES (?, ?, 1, ?, 'running')""",
            (f"attempt-{summary_id}", job_id, AT),
        )


def test_pending_summary_work_is_settled_and_finished_work_kept(
    tmp_path: Path,
) -> None:
    # Catches a queued or retrying summary job left waiting on a worker that no
    # longer claims it, and a running one the startup repair puts back in the
    # queue on every start; and the settlement reaching finished jobs.
    path = tmp_path / "runtime.sqlite3"
    migrations = load_default_migrations()
    apply_migrations(path, 1000, _migrations_before(migrations, MIGRATION_NAME))
    pending = ("summary-queued", "summary-running", "summary-retrying")
    with closing(sqlite3.connect(path)) as connection, connection:
        _insert_user(connection, USER)
        for summary_id, job_status in zip(
            (*pending, "summary-done"),
            ("queued", "running", "retryable_error", "completed"),
            strict=True,
        ):
            _summary_job(connection, summary_id, job_status)

    apply_migrations(path, 1000, migrations)
    repair_inflight_jobs_for_startup(path, 1000)

    with closing(sqlite3.connect(path)) as connection:
        jobs = dict(
            connection.execute(
                """SELECT jobs.logical_key,
                          jobs.status || '/' || processes.status || '/'
                          || COALESCE(processes.current_job_id, '-')
                   FROM jobs JOIN processes USING (process_id)"""
            ).fetchall()
        )
        attempts = connection.execute("SELECT status FROM job_attempts").fetchall()

    assert jobs == {
        **dict.fromkeys(pending, "canceled/canceled/-"),
        "summary-done": "completed/success/-",
    }
    assert attempts == [("canceled",)]

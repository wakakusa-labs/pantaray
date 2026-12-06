"""Memory updates queued with activity summaries survive the upgrade."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pantaray_agents.local_runtime.runtime.job_payload_models import (
    parse_memory_update_job_payload_json,
)
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations

from .support import _insert_user, _migrations_before, apply_migrations

MIGRATION_NAME = "0164_memory_update_without_activity_summaries.sql"
AT = "2026-12-01T10:00:00.000Z"


def _memory_job(
    connection: sqlite3.Connection,
    *,
    user_id: str,
    status: str,
    short_insight_ids: list[str],
    summary_ids: list[str],
) -> None:
    """A Memory update job as the pre-upgrade enqueue wrote it."""
    job_id = f"job-{user_id}"
    process_id = f"process-{user_id}"
    running = status == "running"
    connection.execute(
        """INSERT INTO processes(process_id, user_id, kind, status, started_at,
               updated_at, heartbeat_at, current_job_id, next_event_seq)
           VALUES (?, ?, 'memory', ?, ?, ?, ?, ?, 1)""",
        (
            process_id,
            user_id,
            "running" if running else "enqueued",
            AT,
            AT,
            AT,
            job_id if running else None,
        ),
    )
    connection.execute(
        """INSERT INTO jobs(job_id, user_id, job_type, process_id, status,
               attempt, scheduled_at, logical_key)
           VALUES (?, ?, 'memory_update', ?, ?, ?, ?, ?)""",
        (job_id, user_id, process_id, status, int(running), AT, user_id),
    )
    payload = {
        "job_id": job_id,
        "process_id": process_id,
        "user_id": user_id,
        "enqueued_at": AT,
        "short_insight_ids": short_insight_ids,
        "summary_ids": summary_ids,
        "action_terminals": [],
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
            (f"attempt-{user_id}", job_id, AT),
        )


def test_pending_memory_updates_keep_their_other_evidence(tmp_path: Path) -> None:
    # Catches a queued run that still carries summary ids, which the worker
    # would reject and so lose the Insight handed with it, and a summaries-only
    # run left to fail on an empty payload instead of being retired.
    path = tmp_path / "runtime.sqlite3"
    migrations = load_default_migrations()
    apply_migrations(path, 1000, _migrations_before(migrations, MIGRATION_NAME))
    with closing(sqlite3.connect(path)) as connection, connection:
        _insert_user(connection, "user-mixed")
        _insert_user(connection, "user-summaries")
        _memory_job(
            connection,
            user_id="user-mixed",
            status="queued",
            short_insight_ids=["insight-1"],
            summary_ids=["summary-1"],
        )
        _memory_job(
            connection,
            user_id="user-summaries",
            status="running",
            short_insight_ids=[],
            summary_ids=["summary-2"],
        )
    apply_migrations(path, 1000, migrations)

    with closing(sqlite3.connect(path)) as connection:
        (mixed_payload,) = connection.execute(
            "SELECT payload_json FROM job_payloads WHERE job_id = 'job-user-mixed'"
        ).fetchone()
        mixed_job = connection.execute(
            "SELECT status FROM jobs WHERE job_id = 'job-user-mixed'"
        ).fetchone()
        retired = connection.execute(
            """SELECT jobs.status, processes.status, processes.current_job_id,
                      attempts.status
               FROM jobs
               JOIN processes ON processes.process_id = jobs.process_id
               JOIN job_attempts AS attempts ON attempts.job_id = jobs.job_id
               WHERE jobs.job_id = 'job-user-summaries'"""
        ).fetchone()

    assert mixed_job == ("queued",)
    parsed = parse_memory_update_job_payload_json(str(mixed_payload))
    assert parsed["short_insight_ids"] == ["insight-1"]
    assert retired == ("canceled", "canceled", None, "canceled")

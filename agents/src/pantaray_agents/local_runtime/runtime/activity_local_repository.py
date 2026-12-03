from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from pantaray_agents.local_runtime.storage.migrations import MigrationError
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)
from pantaray_agents.schema.repositories.repository import DBRow, RepositoryResult

_SUCCESS_STATUS = "success"


class SQLiteActivityRuntimeRepository:
    """Read-only access to the activity logs the short Insight recorded."""

    def __init__(self, *, db_path: Path | str, busy_timeout_ms: int) -> None:
        if busy_timeout_ms <= 0:
            raise MigrationError("LOCAL_DB_BUSY_TIMEOUT_MS must be a positive integer")
        self._db_path = str(db_path)
        self._busy_timeout_ms = busy_timeout_ms

    async def get_recent_activity_logs(
        self,
        user_id: str,
        limit: int = 3,
    ) -> RepositoryResult[list[DBRow]]:
        with sqlite3.connect(self._db_path) as connection:
            configure_connection(connection, self._busy_timeout_ms)
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT *
                FROM activity_logs
                WHERE user_id = ?
                  AND status = ?
                ORDER BY period_end DESC
                LIMIT ?
                """,
                (user_id, _SUCCESS_STATUS, limit),
            ).fetchall()
        return RepositoryResult(data=[_normalize_activity_row(row) for row in rows])

    async def get_activity_logs_by_period_end_range(
        self,
        *,
        user_id: str,
        period_end_from: str,
        period_end_to: str,
        limit: int = 2,
    ) -> RepositoryResult[list[DBRow]]:
        with sqlite3.connect(self._db_path) as connection:
            configure_connection(connection, self._busy_timeout_ms)
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT *
                FROM activity_logs
                WHERE user_id = ?
                  AND status = ?
                  AND period_end >= ?
                  AND period_end <= ?
                ORDER BY period_end ASC
                LIMIT ?
                """,
                (user_id, _SUCCESS_STATUS, period_end_from, period_end_to, limit),
            ).fetchall()
        return RepositoryResult(data=[_normalize_activity_row(row) for row in rows])

    async def list_active_user_ids_since(
        self,
        *,
        created_at_from_iso: str,
    ) -> RepositoryResult[list[str]]:
        with sqlite3.connect(self._db_path) as connection:
            configure_connection(connection, self._busy_timeout_ms)
            rows = connection.execute(
                """
                SELECT DISTINCT user_id
                FROM activity_logs
                WHERE created_at >= ?
                ORDER BY user_id ASC
                """,
                (created_at_from_iso,),
            ).fetchall()
        return RepositoryResult(data=[str(row[0]) for row in rows if row and row[0]])

    async def get_activity_log(self, **_: object) -> RepositoryResult[DBRow]:
        raise MigrationError(
            "SQLiteActivityRuntimeRepository must not be used for activity_log persistence"
        )

    async def save_activity_log(self, **_: object) -> RepositoryResult[DBRow]:
        raise MigrationError(
            "SQLiteActivityRuntimeRepository must not be used for activity_log persistence"
        )

    async def update_activity_log(self, **_: object) -> RepositoryResult[DBRow]:
        raise MigrationError(
            "SQLiteActivityRuntimeRepository must not be used for activity_log persistence"
        )


def _normalize_activity_row(row: sqlite3.Row) -> DBRow:
    data: DBRow = {}
    for key in row.keys():
        value = row[key]
        if key in {"error", "source_capture_paths", "source_ids"}:
            data[key] = _decode_json_column(value, column=key)
            continue
        data[key] = value
    return data


def _decode_json_column(value: object, *, column: str) -> object:
    if value is None:
        return None
    if not isinstance(value, str):
        raise MigrationError(f"{column} must be stored as JSON text")
    if not value.strip():
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise MigrationError(f"{column} must be valid JSON") from exc

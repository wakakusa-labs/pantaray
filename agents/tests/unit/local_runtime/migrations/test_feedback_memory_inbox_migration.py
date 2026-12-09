"""A pending verified correction keeps its delivery identity on upgrade."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from pantaray_agents.local_runtime.storage.migrations import load_default_migrations

from .support import (
    _insert_user,
    _migrations_before,
    _migrations_through,
    apply_migrations,
)

_MIGRATION = "0175_feedback_memory_inbox.sql"
_ORDINARY = "builtin.memory_update"
_FEEDBACK = "builtin.feedback_memory_update"
_VERIFIED = "action.feedback_verified"
_NOON = "2026-03-23T12:00:00Z"
_LATER = "2026-03-23T12:01:00Z"


def test_upgrade_moves_only_old_verified_feedback_for_all_owners(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    migrations = load_default_migrations()
    previous = _migrations_before(migrations, _MIGRATION)
    apply_migrations(db_path=db_path, busy_timeout_ms=1_000, migrations=previous)
    events = (
        (_ORDINARY, "user-1", _VERIFIED, '{"process_id": "feedback-1"}', _NOON),
        (_ORDINARY, "user-1", "insight.recorded", '{"insight_id": "i-1"}', _NOON),
        (_ORDINARY, "user-2", _VERIFIED, '{"process_id": "feedback-2"}', _LATER),
        (_ORDINARY, "user-1", _VERIFIED, '{"process_id": "feedback-3"}', _LATER),
        ("another-hook", "user-2", _VERIFIED, '{"process_id": "feedback-4"}', _NOON),
        (_FEEDBACK, "user-2", _VERIFIED, '{"process_id": "feedback-5"}', _LATER),
    )
    with closing(sqlite3.connect(db_path)) as connection, connection:
        _insert_user(connection, "user-1")
        _insert_user(connection, "user-2")
        connection.executemany(
            """
            INSERT INTO hook_inbox(hook_id, user_id, event_name, payload_json, occurred_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            events,
        )

    expected = [
        (
            delivery_id,
            _FEEDBACK if hook == _ORDINARY and event == _VERIFIED else hook,
            user,
            event,
            payload,
            occurred_at,
        )
        for delivery_id, (hook, user, event, payload, occurred_at) in enumerate(
            events, 1
        )
    ]
    through = _migrations_through(migrations, _MIGRATION)
    for _ in range(2):
        apply_migrations(db_path=db_path, busy_timeout_ms=1_000, migrations=through)
        with closing(sqlite3.connect(db_path)) as connection:
            assert (
                connection.execute(
                    """
                SELECT delivery_id, hook_id, user_id, event_name, payload_json, occurred_at
                FROM hook_inbox ORDER BY delivery_id
                """
                ).fetchall()
                == expected
            )

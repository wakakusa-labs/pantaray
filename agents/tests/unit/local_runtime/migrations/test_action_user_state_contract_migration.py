from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.storage.migrations import (
    load_default_migrations,
)
from pantaray_agents.local_runtime.storage.migrations.connection import (
    configure_connection,
)

from ..migrated_db import prepare_test_database
from .support import _insert_user

BUSY_TIMEOUT_MS = 1_000
TIMESTAMP = "2026-08-29T00:00:00Z"


def test_a_user_request_is_adopted_pending_or_not_executed(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, BUSY_TIMEOUT_MS, load_default_migrations())
    with sqlite3.connect(db_path) as connection:
        configure_connection(connection, BUSY_TIMEOUT_MS)
        with connection:
            _insert_user(connection, "user-1")
            connection.execute(
                """
                INSERT INTO agent_actions(
                    action_id,user_id,initial_user_message_id,execution_target_json,
                    status,final_output,prompt_name,prompt_version,created_at,updated_at
                ) VALUES ('action-1','user-1','message-1','{"kind":"scratch"}',
                          'processing','','action','1',?,?)
                """,
                (TIMESTAMP, TIMESTAMP),
            )
            connection.execute(
                """
                INSERT INTO processes(
                    process_id,user_id,kind,status,action_id,started_at,updated_at,
                    heartbeat_at,next_event_seq
                ) VALUES ('process-1','user-1','action','running','action-1',?,?,?,1)
                """,
                (TIMESTAMP, TIMESTAMP, TIMESTAMP),
            )
            connection.executemany(
                """
                INSERT INTO agent_action_steps(
                    step_id,action_id,user_id,step_number,local_step_number,
                    short_step_id,step_type,step_name,status,goal_handle,
                    user_request_text,user_message_id,user_message_json,
                    accepted_sequence,adoption_canceled_at,expected_process_id,
                    adopted_process_id,created_at
                ) VALUES (?,?,?, ?,?,?, 'user_request','user_request','success','S',
                          ?,?,'{}', ?,?,?,?,?)
                """,
                (
                    (
                        "adopted",
                        "action-1",
                        "user-1",
                        1,
                        1,
                        "S-1-USER",
                        "adopted request",
                        "message-adopted",
                        1,
                        None,
                        None,
                        "process-1",
                        TIMESTAMP,
                    ),
                    (
                        "pending",
                        "action-1",
                        "user-1",
                        None,
                        None,
                        None,
                        "pending request",
                        "message-pending",
                        2,
                        None,
                        "process-1",
                        None,
                        TIMESTAMP,
                    ),
                    (
                        "not-executed",
                        "action-1",
                        "user-1",
                        None,
                        None,
                        None,
                        "canceled request",
                        "message-canceled",
                        3,
                        TIMESTAMP,
                        "process-1",
                        None,
                        TIMESTAMP,
                    ),
                ),
            )

        with pytest.raises(sqlite3.IntegrityError, match="step_type <> 'user_request'"):
            connection.execute(
                """
                INSERT INTO agent_action_steps(
                    step_id,action_id,user_id,step_type,step_name,status,goal_handle,
                    user_request_text,user_message_id,user_message_json,
                    accepted_sequence,created_at
                ) VALUES ('unowned','action-1','user-1','user_request','user_request',
                          'success','S','invalid','message-invalid','{}',4,?)
                """,
                (TIMESTAMP,),
            )
        states = connection.execute(
            """
            SELECT step_id,step_number,adoption_canceled_at,expected_process_id,
                   adopted_process_id
            FROM agent_action_steps ORDER BY accepted_sequence
            """
        ).fetchall()
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()

    assert states == [
        ("adopted", 1, None, None, "process-1"),
        ("pending", None, None, "process-1", None),
        ("not-executed", None, TIMESTAMP, "process-1", None),
    ]
    assert violations == []

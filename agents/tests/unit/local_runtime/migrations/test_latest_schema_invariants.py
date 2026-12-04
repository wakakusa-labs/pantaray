"""Constraints and history indexes of a fully migrated fresh database.

Several runtime tests build the tables they read by hand; these checks run on
the schema a new install gets from the migrations. Standalone indexes and
triggers are the parts a table rebuild drops unless it recreates them.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.action_conversation.repository import (
    read_action_conversation_history_page_in_connection,
)
from pantaray_agents.local_runtime.action_conversation.sqlite_visibility import (
    register_action_tool_visibility_sqlite,
)
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations

from ..migrated_db import prepare_test_database

BUSY_TIMEOUT_MS = 1_000
AT = "2026-12-01T00:00:00Z"
USER_STEP = """INSERT INTO agent_action_steps(
    step_id,action_id,user_id,step_number,local_step_number,short_step_id,
    step_type,step_name,status,goal_handle,user_request_text,user_message_id,
    user_message_json,accepted_sequence,adopted_process_id,expected_process_id,
    started_at,completed_at,created_at)
  VALUES (?,'action-1','user-1',?,?,?,'user_request','user_request','success',
          'S','request',?,'{}',?,?,?,?,?,?)"""
ASSISTANT_STEP = """INSERT INTO agent_action_steps(
    step_id,action_id,user_id,step_number,local_step_number,short_step_id,
    step_type,step_name,status,goal_handle,llm_response_text,adopted_process_id,
    started_at,completed_at,created_at)
  VALUES (?,'action-1','user-1',?,2,'S-2-ASSISTANT','assistant_message',
          'assistant_message','success','S','reply','run-1',?,?,?)"""


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, BUSY_TIMEOUT_MS, load_default_migrations())
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA foreign_keys = ON")
    register_action_tool_visibility_sqlite(connection)
    with connection:
        _seed_running_action(connection)
    try:
        yield connection
    finally:
        connection.close()


def _seed_running_action(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO users(user_id,ui_language,created_at,updated_at) "
        "VALUES ('user-1','ja',?,?)",
        (AT, AT),
    )
    connection.execute(
        """INSERT INTO agent_actions(
            action_id,user_id,initial_user_message_id,execution_target_json,
            status,final_output,prompt_name,prompt_version,created_at,updated_at)
          VALUES ('action-1','user-1','message-1','{"kind":"scratch"}',
                  'processing','','action','1',?,?)""",
        (AT, AT),
    )
    _insert_process(connection, "run-0", kind="action", status="completed")
    _insert_process(connection, "run-1", kind="action", status="running")
    _insert_process(connection, "insight-1", kind="insight", status="running")
    _insert_job(connection, "job-1", status="queued", process_id="run-1")
    connection.execute(
        USER_STEP,
        ("user-step", 1, 1, "S-1-USER", "message-1", 1, "run-1", None) + (AT, AT, AT),
    )
    connection.execute(
        USER_STEP,
        ("pending-step", None, None, None, "message-2", 2, None, "run-1")
        + (None, None, AT),
    )


def _insert_process(
    connection: sqlite3.Connection, process_id: str, *, kind: str, status: str
) -> None:
    connection.execute(
        """INSERT INTO processes(
            process_id,user_id,kind,status,action_id,started_at,updated_at,
            heartbeat_at,next_event_seq)
          VALUES (?,'user-1',?,?,'action-1',?,?,?,1)""",
        (process_id, kind, status, AT, AT, AT),
    )


def _insert_job(
    connection: sqlite3.Connection,
    job_id: str,
    *,
    status: str,
    process_id: str | None = None,
) -> None:
    connection.execute(
        """INSERT INTO jobs(
            job_id,user_id,job_type,process_id,status,scheduled_at,logical_key)
          VALUES (?,'user-1','execute_action',?,?,?,'action-1')""",
        (job_id, process_id, status, AT),
    )


def test_an_action_runs_at_most_one_active_job_and_process(
    connection: sqlite3.Connection,
) -> None:
    # A second live job or process for one Action would run it twice.
    with pytest.raises(sqlite3.IntegrityError, match=r"jobs\.logical_key"):
        _insert_job(connection, "job-retry", status="retryable_error")
    with pytest.raises(sqlite3.IntegrityError, match=r"processes\.action_id"):
        _insert_process(connection, "run-2", kind="action", status="paused")

    _insert_job(connection, "job-done", status="completed")
    _insert_process(connection, "run-done", kind="action", status="completed")


def test_a_user_step_keeps_the_run_it_was_accepted_into(
    connection: sqlite3.Connection,
) -> None:
    # History and resume locate a request's run through these references.
    for statement in (
        "UPDATE agent_action_steps SET adopted_process_id='run-0' "
        "WHERE step_id='user-step'",
        "UPDATE agent_action_steps SET accepted_sequence=7 WHERE step_id='user-step'",
        "UPDATE agent_action_steps SET expected_process_id='run-0' "
        "WHERE step_id='pending-step'",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="Action USER process"):
            connection.execute(statement)
    with pytest.raises(sqlite3.IntegrityError, match="Action USER process"):
        connection.execute(
            USER_STEP,
            ("foreign-step", None, None, None, "message-3", 3, None, "insight-1")
            + (None, None, AT),
        )
    with pytest.raises(sqlite3.IntegrityError, match="kind is immutable"):
        connection.execute(
            "UPDATE processes SET kind='insight' WHERE process_id='run-1'"
        )


def test_messages_replies_and_public_events_are_recorded_once(
    connection: sqlite3.Connection,
) -> None:
    # A retried submit must not queue the same request twice, and clients
    # replay public events by sequence.
    with pytest.raises(
        sqlite3.IntegrityError, match=r"agent_action_steps\.user_message_id"
    ):
        connection.execute(
            USER_STEP,
            ("retried-step", None, None, None, "message-2", 3, None, "run-1")
            + (None, None, AT),
        )
    connection.execute(ASSISTANT_STEP, ("assistant-1", 2, AT, AT, AT))
    with pytest.raises(
        sqlite3.IntegrityError, match=r"agent_action_steps\.short_step_id"
    ):
        connection.execute(ASSISTANT_STEP, ("assistant-2", 3, AT, AT, AT))
    event = """INSERT INTO agent_process_events(
        event_id,user_id,action_id,sequence,event_name,payload,created_at)
      VALUES (?,'user-1','action-1',1,'action_requested','{}',?)"""
    connection.execute(event, ("event-1", AT))
    with pytest.raises(
        sqlite3.IntegrityError, match=r"agent_process_events\.action_id"
    ):
        connection.execute(event, ("event-2", AT))


def test_a_message_only_suggestion_never_owns_an_action(
    connection: sqlite3.Connection,
) -> None:
    # Such a Suggestion is answered in a conversation, not run as its Action.
    connection.execute(
        """INSERT INTO agent_suggestions(
            suggestion_id,user_id,status,answer,has_suggestion,
            interaction_contract,created_at,updated_at)
          VALUES ('note-1','user-1','success','FYI',1,'message_only',?,?)""",
        (AT, AT),
    )
    with pytest.raises(sqlite3.IntegrityError, match="must not own action rows"):
        connection.execute(
            "UPDATE agent_actions SET suggestion_id='note-1' WHERE action_id='action-1'"
        )
    with pytest.raises(sqlite3.IntegrityError, match="must not own action rows"):
        connection.execute(
            """INSERT INTO agent_actions(
                action_id,user_id,suggestion_id,initial_user_message_id,
                execution_target_json,status,final_output,prompt_name,
                prompt_version,created_at,updated_at)
              VALUES ('action-2','user-1','note-1','message-9',
                      '{"kind":"scratch"}','queued','','action','1',?,?)""",
            (AT, AT),
        )


def test_history_reads_seek_the_migrated_indexes_without_sorting(
    connection: sqlite3.Connection,
) -> None:
    # Every history page runs these queries; a sort over all steps of a long
    # Action would grow each page read with the Action's length.
    statements: list[str] = []
    connection.set_trace_callback(statements.append)
    connection.execute("BEGIN")
    cursor: str | None = None
    read_steps: list[str] = []
    for _ in range(2):  # the latest runs, then the requests not yet adopted
        page = read_action_conversation_history_page_in_connection(
            connection=connection,
            user_id="user-1",
            action_id="action-1",
            cursor=cursor,
            limit=10,
        )
        read_steps.extend(row.step_id for row in page.rows)
        cursor = page.next_cursor
    connection.set_trace_callback(None)
    assert read_steps == ["user-step", "pending-step"]

    step_reads = [sql for sql in statements if "agent_action_steps" in sql]
    details = [
        str(row[3])
        for sql in step_reads
        for row in connection.execute(f"EXPLAIN QUERY PLAN {sql}")
    ]
    for index in (
        "idx_agent_action_steps_action_timeline",
        "idx_agent_action_steps_adopted_process",
        "idx_agent_action_steps_adopted_user_timeline",
        "idx_agent_action_steps_unadopted_user_sequence",
    ):
        assert any(index in detail for detail in details), index
    assert not [detail for detail in details if "TEMP B-TREE" in detail]

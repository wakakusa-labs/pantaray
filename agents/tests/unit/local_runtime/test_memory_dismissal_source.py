"""Dismissed and rated suggestions as a source of the unified Memory run."""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.hooks.events import (
    InsightRecorded,
    SuggestionDismissed,
)
from pantaray_agents.local_runtime.hooks.inbox import record_event
from pantaray_agents.local_runtime.memory_catalog.run_workspace import (
    MemoryRunWorkspaceScope,
)
from pantaray_agents.local_runtime.runtime.job_payload_models import (
    parse_memory_update_job_payload_json,
)
from pantaray_agents.local_runtime.runtime.memory_dismissal_range import (
    MEMORY_DISMISSAL_MAX_CHARS,
    read_dismissed_suggestions,
)
from pantaray_agents.local_runtime.runtime.session_store import import_desktop_session
from pantaray_agents.local_runtime.storage.migrations import (
    apply_migrations,
    load_default_migrations,
)
from pantaray_agents.local_runtime.suggestion_rating import Bad, Good, write_rating
from pantaray_agents.local_runtime.todos import core
from pantaray_agents.local_runtime.todos.writes import (
    suggestion_todo_id,
    update_todo,
)
from pantaray_agents.local_runtime.tooling.memory_file_editor import (
    LocalMemoryFileEditorRuntime,
)
from pantaray_agents.tasks.memory_update_context import prepare_memory_update_run

from .memory_update_hook import Tick, finish_memory_jobs, memory_payloads, record, tick
from .migrated_db import prepare_test_database

__all__ = ["tick"]

NOW = datetime(2026, 10, 9, 3, 0, tzinfo=UTC)
# An hour after NOW: whatever was recorded by NOW has waited long enough.
WAITED = NOW + timedelta(hours=1)


def _db(tmp_path: Path) -> Path:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, 1_000, load_default_migrations())
    import_desktop_session(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-1",
        desktop_access_token="header.payload.signature",
        expires_at="2099-08-16T00:00:00Z",
        session_version="1",
    )
    return db_path


def _at(minutes_ago: int) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _dismiss(
    db_path: Path,
    suggestion_id: str,
    answer: str,
    *,
    minutes_ago: int,
    reason: str | None = None,
    with_event: bool = True,
) -> None:
    at = _at(minutes_ago)
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO agent_suggestions(
                suggestion_id, user_id, status, answer, prompt_name, prompt_version,
                has_suggestion, interaction_contract, user_reaction, rejected_at,
                action_status, dismiss_reason, created_at, updated_at
            ) VALUES (?, 'user-1', 'success', ?, 'suggestion', '1', 1,
                      'action_offer', 'rejected', ?, 'idle', ?, ?, ?)
            """,
            (suggestion_id, answer, at, reason, at, at),
        )
        if with_event:
            record_event(
                connection,
                user_id="user-1",
                event=SuggestionDismissed(suggestion_id=suggestion_id),
                occurred_at=at,
            )


def _reply(db_path: Path, suggestion_id: str) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO processes(
                process_id, user_id, kind, status, action_id, next_event_seq,
                started_at, updated_at, heartbeat_at
            ) VALUES ('process-1', 'user-1', 'action', 'running', 'action-1', 1,
                      ?, ?, ?)
            """,
            (_at(0), _at(0), _at(0)),
        )
        connection.execute(
            """
            INSERT INTO agent_action_steps(
                step_id, action_id, user_id, step_number, local_step_number,
                short_step_id, step_type, step_name, status, goal_handle,
                retry_count, prompt_tokens, completion_tokens, llm_response_text,
                adopted_process_id, source_suggestion_id, started_at, completed_at,
                created_at
            ) VALUES (?, 'action-1', 'user-1', 1, 1, 'S-1-ASSISTANT',
                      'assistant_message', 'assistant_message', 'success', 'S',
                      0, 0, 0, 'offer', 'process-1', ?, ?, ?, ?)
            """,
            (f"step-{suggestion_id}", suggestion_id, _at(0), _at(0), _at(0)),
        )


def _handed(db_path: Path) -> list[list[str] | None]:
    return [p.get("dismissed_suggestion_ids") for p in memory_payloads(db_path)]


def _insight(db_path: Path) -> None:
    record(
        db_path,
        InsightRecorded(insight_id=f"insight-{uuid.uuid4().hex[:8]}"),
        at=NOW.isoformat().replace("+00:00", "Z"),
    )


def test_a_recent_dismissal_waits_for_the_hour_even_with_an_insight(
    tmp_path: Path, tick: Tick
) -> None:
    db_path = _db(tmp_path)
    _dismiss(db_path, "s-1", "Shall I draft the notes?", minutes_ago=5)
    _insight(db_path)

    tick(db_path, NOW)

    assert _handed(db_path) == []


def test_a_dismissal_older_than_an_hour_starts_a_run_of_its_own(
    tmp_path: Path, tick: Tick
) -> None:
    db_path = _db(tmp_path)
    _dismiss(db_path, "s-1", "Shall I draft the notes?", minutes_ago=20)

    tick(db_path, WAITED)

    assert _handed(db_path) == [["s-1"]]


def test_each_dismissal_is_handed_once(tmp_path: Path, tick: Tick) -> None:
    db_path = _db(tmp_path)
    _dismiss(db_path, "s-1", "Shall I draft the notes?", minutes_ago=2)
    _insight(db_path)

    tick(db_path, WAITED)
    finish_memory_jobs(db_path)
    _dismiss(db_path, "s-2", "Shall I file the invoice?", minutes_ago=-90)
    _insight(db_path)
    tick(db_path, WAITED + timedelta(hours=2))
    finish_memory_jobs(db_path)
    _insight(db_path)
    tick(db_path, WAITED + timedelta(hours=4))

    assert _handed(db_path) == [["s-1"], ["s-2"], None]


def test_a_long_reason_backlog_is_split_across_runs_without_skipping(
    tmp_path: Path, tick: Tick
) -> None:
    db_path = _db(tmp_path)
    half = "x" * (MEMORY_DISMISSAL_MAX_CHARS // 2)
    _dismiss(db_path, "s-1", "Draft it?", minutes_ago=40, reason=half)
    _dismiss(db_path, "s-2", "File it?", minutes_ago=39, reason=half)
    _dismiss(db_path, "s-3", "Book it?", minutes_ago=38, reason=half)
    oversized = "y" * (MEMORY_DISMISSAL_MAX_CHARS + 1)
    _dismiss(db_path, "s-4", "Send it?", minutes_ago=37, reason=oversized)
    _dismiss(db_path, "s-5", "Plan it?", minutes_ago=36)

    for _ in range(5):
        tick(db_path, WAITED)
        finish_memory_jobs(db_path)

    # A dismissal over the bound on its own still goes, alone.
    assert _handed(db_path) == [["s-1"], ["s-2"], ["s-3"], ["s-4"], ["s-5"]]


def test_a_dismissal_replied_to_or_undone_before_the_run_is_not_handed(
    tmp_path: Path, tick: Tick
) -> None:
    # Catches a dismissal handed after the user answered it (its Action carries
    # it) or took it back, and such an event left pending to start runs.
    db_path = _db(tmp_path)
    _dismiss(db_path, "s-1", "Shall I draft the notes?", minutes_ago=20)
    _reply(db_path, "s-1")
    _dismiss(db_path, "s-2", "Shall I file the invoice?", minutes_ago=20)
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "UPDATE agent_suggestions SET user_reaction = 'accepted' "
            "WHERE suggestion_id = 's-2'"
        )

    tick(db_path, WAITED)

    assert _handed(db_path) == []
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM hook_inbox").fetchone() == (0,)
    with sqlite3.connect(db_path) as connection:
        assert (
            read_dismissed_suggestions(
                connection, user_id="user-1", suggestion_ids=("s-1",)
            )
            == ()
        )


def test_the_next_run_reads_each_unanswered_dismissal_with_its_reason(
    tmp_path: Path, tick: Tick
) -> None:
    db_path = _db(tmp_path)
    _dismiss(
        db_path,
        "s-1",
        "Shall I draft the release notes?",
        minutes_ago=20,
        reason="I write those myself.",
    )
    _dismiss(db_path, "s-2", "Shall I file the invoice?", minutes_ago=10)
    _dismiss(db_path, "s-3", "Shall I book the room?", minutes_ago=5)
    tick(db_path, WAITED)
    # Answered after the run was queued, so its Action carries it instead.
    _reply(db_path, "s-3")

    with sqlite3.connect(db_path) as connection:
        payload = parse_memory_update_job_payload_json(
            connection.execute("SELECT payload_json FROM job_payloads").fetchone()[0]
        )
    runtime = LocalMemoryFileEditorRuntime(
        artifact_root=tmp_path / "artifacts", db_path=db_path, busy_timeout_ms=1_000
    )
    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=payload, workspace_scope=scope
        )

    assert payload.get("dismissed_suggestion_ids") == ["s-1", "s-2", "s-3"]
    first, second = prepared.context.suggestion_feedback.split("\n\n### ")
    assert first.startswith(
        "### suggestion s-1\nShall I draft the release notes?\n\n- Dismissed ("
    )
    assert first.endswith("), the user's reason: I write those myself.")
    assert second.startswith(
        "suggestion s-2\nShall I file the invoice?\n\n- Dismissed ("
    )
    assert second.endswith(")")
    assert prepared.has_evidence


def test_the_next_run_reads_a_deleted_suggestion_todo_as_such(
    tmp_path: Path, tick: Tick, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _db(tmp_path)
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO agent_suggestions(
                suggestion_id, user_id, status, answer, prompt_name, prompt_version,
                has_suggestion, interaction_contract, created_at, updated_at
            ) VALUES ('s-1', 'user-1', 'success', 'The venue closes early.',
                      'suggestion', '1', 1, 'message_only', ?, ?)
            """,
            (_at(30), _at(30)),
        )
        connection.execute(
            """
            INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
              suggestion_id, starts_on, created_at)
            VALUES (?, 'user-1', 'Move the dinner', 'ai', 'suggestion', 's-1',
                    '2026-10-09', ?)
            """,
            (suggestion_todo_id("s-1"), _at(30)),
        )
    update_todo(
        user_id="user-1",
        todo_id=suggestion_todo_id("s-1"),
        step=lambda todo: core.delete_by_user(todo, now=_at(20)),
    )

    tick(db_path, WAITED)

    with sqlite3.connect(db_path) as connection:
        payload = parse_memory_update_job_payload_json(
            connection.execute("SELECT payload_json FROM job_payloads").fetchone()[0]
        )
    runtime = LocalMemoryFileEditorRuntime(
        artifact_root=tmp_path / "artifacts", db_path=db_path, busy_timeout_ms=1_000
    )
    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=payload, workspace_scope=scope
        )

    assert prepared.context.suggestion_feedback.startswith(
        "### suggestion s-1\nThe venue closes early.\n\n"
        "- The user deleted its TODO without taking it up ("
    )


def test_dismissals_recorded_before_the_cursor_existed_are_not_handed(
    tmp_path: Path, tick: Tick
) -> None:
    db_path = tmp_path / "runtime.db"
    migrations = load_default_migrations()
    apply_migrations(
        db_path, 1_000, tuple(spec for spec in migrations if spec.version < 128)
    )
    import_desktop_session(
        db_path=db_path,
        busy_timeout_ms=1_000,
        user_id="user-1",
        desktop_access_token="header.payload.signature",
        expires_at="2099-08-16T00:00:00Z",
        session_version="1",
    )
    _dismiss(
        db_path, "s-old", "Shall I draft the notes?", minutes_ago=60, with_event=False
    )
    apply_migrations(db_path, 1_000, migrations)
    _dismiss(db_path, "s-new", "Shall I file the invoice?", minutes_ago=20)

    tick(db_path, WAITED)

    assert _handed(db_path) == [["s-new"]]


def _suggest(db_path: Path, suggestion_id: str, answer: str) -> None:
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO agent_suggestions(
                suggestion_id, user_id, status, answer, prompt_name, prompt_version,
                has_suggestion, interaction_contract, created_at, updated_at
            ) VALUES (?, 'user-1', 'success', ?, 'suggestion', '1', 1,
                      'message_only', ?, ?)
            """,
            (suggestion_id, answer, _at(60), _at(60)),
        )


def _rate(
    db_path: Path, suggestion_id: str, rating: Good | Bad | None, *, minutes_ago: int
) -> None:
    with closing(sqlite3.connect(db_path)) as connection:
        write_rating(
            connection,
            user_id="user-1",
            suggestion_id=suggestion_id,
            rating=rating,
            now=_at(minutes_ago),
        )


def _prepared_feedback(tmp_path: Path, db_path: Path) -> str:
    with sqlite3.connect(db_path) as connection:
        payload = parse_memory_update_job_payload_json(
            connection.execute("SELECT payload_json FROM job_payloads").fetchone()[0]
        )
    runtime = LocalMemoryFileEditorRuntime(
        artifact_root=tmp_path / "artifacts", db_path=db_path, busy_timeout_ms=1_000
    )
    with MemoryRunWorkspaceScope() as scope:
        prepared = prepare_memory_update_run(
            runtime=runtime, payload=payload, workspace_scope=scope
        )
    return prepared.context.suggestion_feedback


def test_a_rating_starts_a_run_and_is_read_with_its_reason(
    tmp_path: Path, tick: Tick
) -> None:
    db_path = _db(tmp_path)
    _suggest(db_path, "s-1", "Shall I draft the notes?")
    _suggest(db_path, "s-2", "The venue closes early.")
    _rate(db_path, "s-1", Bad(reason=None), minutes_ago=25)
    _rate(db_path, "s-1", Bad(reason="I write those myself."), minutes_ago=24)
    _rate(db_path, "s-2", Good(), minutes_ago=20)

    tick(db_path, WAITED)

    assert [p.get("rated_suggestion_ids") for p in memory_payloads(db_path)] == [
        ["s-1", "s-2"]
    ]
    first, second = _prepared_feedback(tmp_path, db_path).split("\n\n### ")
    assert first.startswith(
        "### suggestion s-1\nShall I draft the notes?\n\n- Rated bad by the user ("
    )
    assert first.endswith("), the user's reason: I write those myself.")
    assert second.startswith(
        "suggestion s-2\nThe venue closes early.\n\n- Rated good by the user ("
    )


def test_a_rating_taken_back_before_the_run_is_not_handed(
    tmp_path: Path, tick: Tick
) -> None:
    # Catches a withdrawn rating reaching memory, either as a pending event or
    # as a pinned id read after the user took it back.
    db_path = _db(tmp_path)
    _suggest(db_path, "s-1", "Shall I draft the notes?")
    _suggest(db_path, "s-2", "Shall I file the invoice?")
    _rate(db_path, "s-1", Good(), minutes_ago=20)
    _rate(db_path, "s-1", None, minutes_ago=19)
    _rate(db_path, "s-2", Bad(reason=None), minutes_ago=18)

    tick(db_path, WAITED)
    _rate(db_path, "s-2", None, minutes_ago=1)

    assert [p.get("rated_suggestion_ids") for p in memory_payloads(db_path)] == [
        ["s-2"]
    ]
    assert _prepared_feedback(tmp_path, db_path) == ""
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM hook_inbox").fetchone() == (0,)


def test_a_bad_rating_whose_todo_was_deleted_is_one_entry_with_the_typed_reason(
    tmp_path: Path, tick: Tick, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Catches the deletion's dismissal and the rating reaching memory as two
    # copies of the suggestion, or the reason dropped from either.
    db_path = _db(tmp_path)
    monkeypatch.setenv("LOCAL_DB_PATH", str(db_path))
    monkeypatch.setenv("LOCAL_DB_BUSY_TIMEOUT_MS", "1000")
    _suggest(db_path, "s-1", "The venue closes early.")
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
              suggestion_id, starts_on, created_at)
            VALUES (?, 'user-1', 'Move the dinner', 'ai', 'suggestion', 's-1',
                    '2026-10-09', ?)
            """,
            (suggestion_todo_id("s-1"), _at(30)),
        )
    _rate(db_path, "s-1", Bad(reason="We already moved it."), minutes_ago=21)
    update_todo(
        user_id="user-1",
        todo_id=suggestion_todo_id("s-1"),
        step=lambda todo: core.delete_by_user(todo, now=_at(20)),
    )

    tick(db_path, WAITED)

    feedback = _prepared_feedback(tmp_path, db_path)
    assert feedback.count("### suggestion s-1") == 1
    assert feedback.count("We already moved it.") == 1
    rating, deletion = feedback.split("\n\n")[1].split("\n")
    assert rating.endswith("), the user's reason: We already moved it.")
    assert deletion.startswith("- The user deleted its TODO without taking it up (")
    assert deletion.endswith(")")

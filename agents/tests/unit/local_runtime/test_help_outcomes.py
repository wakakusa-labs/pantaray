"""Which delivered suggestions and Actions a Memory update looks back on."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pantaray_agents.local_runtime.memory_catalog.connection import (
    open_memory_catalog_connection,
)
from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_TODO_PICKUP_REQUEST_TEXT,
    ACTION_TODO_PICKUP_STEP_NAME,
    ACTION_USER_STEP_NAME,
)
from pantaray_agents.local_runtime.runtime.help_outcomes import (
    MAX_OUTCOMES_PER_RUN,
    DueOutcome,
    OutcomeStatus,
    load_due_outcomes,
    outcome_due_at,
    record_outcome_statuses_in_connection,
)
from pantaray_agents.local_runtime.runtime.memory_update_progress import (
    append_memory_outcomes_looked_back_in_connection,
    append_memory_update_completed_in_connection,
)
from pantaray_agents.local_runtime.runtime.utc_timestamps import format_utc_iso
from pantaray_agents.local_runtime.storage.migrations import load_default_migrations
from pantaray_agents.schema.agent.action_message import ActionUserMessageInput
from pantaray_agents.schema.agent.action_message_codec import (
    render_action_user_request_text,
)
from pantaray_agents.tasks.action_user_message import serialize_action_user_message

from .migrated_db import prepare_test_database

BUSY_TIMEOUT_MS = 1_000
USER_ID = "user-1"
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("age", "after", "expected_by", "expected"),
    [
        (timedelta(days=1) - timedelta(seconds=1), timedelta(days=45), None, None),
        (timedelta(days=1), timedelta(days=45), None, 1),
        # Passed 1 and 7 since the last run: only 7, never a backfilled 1.
        (timedelta(days=8), timedelta(days=45), None, 7),
        # 7 fell before the last run, which already looked back on it.
        (timedelta(days=8), timedelta(days=1), None, None),
        (timedelta(days=31), timedelta(days=2), None, 30),
        # Still open after the checkpoints: every 30 days from the last one.
        (timedelta(days=59), timedelta(days=2), None, None),
        (timedelta(days=61), timedelta(days=2), None, 60),
        (timedelta(days=400), timedelta(days=11), None, 390),
        # The time its outcome should be known by brings it back that day...
        (timedelta(days=45), timedelta(days=2), timedelta(days=1), 44),
        # ...a later checkpoint in the same range taking its place...
        (timedelta(days=31), timedelta(days=2), timedelta(days=1, hours=12), 30),
        # ...not before it passes, and still once an earlier run's range held it.
        (timedelta(days=45), timedelta(days=2), -timedelta(days=1), None),
        (timedelta(days=45), timedelta(days=2), timedelta(days=3), 42),
    ],
)
def test_an_open_item_is_due_at_the_latest_moment_since_the_last_run(
    age: timedelta,
    after: timedelta,
    expected_by: timedelta | None,
    expected: int | None,
) -> None:
    """``expected_by`` and ``expected`` count back from now and on from delivery."""

    delivered_at = NOW - age
    due_at = outcome_due_at(
        delivered_at=delivered_at,
        expected_by=None if expected_by is None else NOW - expected_by,
        after=NOW - after,
        through=NOW,
    )

    assert due_at == (
        None if expected is None else delivered_at + timedelta(days=expected)
    )


def _database(tmp_path: Path) -> Path:
    db_path = tmp_path / "runtime.db"
    prepare_test_database(db_path, BUSY_TIMEOUT_MS, load_default_migrations())
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "INSERT INTO users(user_id, ui_language, created_at, updated_at)"
            " VALUES (?, 'en', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (USER_ID,),
        )
    return db_path


def _deliver(
    db_path: Path,
    suggestion_id: str,
    *,
    age: timedelta,
    summary: str = "",
    has_suggestion: int = 1,
    contract: str = "message_only",
) -> None:
    delivered = format_utc_iso(NOW - age)
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO agent_suggestions(
                suggestion_id, user_id, status, answer, has_suggestion,
                interaction_contract, suggestion_summary, created_at, updated_at
            ) VALUES (?, ?, 'success', 'Try the shorter checklist.', ?, ?, ?, ?, ?)
            """,
            (
                suggestion_id,
                USER_ID,
                has_suggestion,
                contract,
                summary,
                delivered,
                delivered,
            ),
        )
        connection.execute(
            """
            INSERT INTO processes(
                process_id, user_id, kind, status, suggestion_id, started_at,
                updated_at, completed_at, heartbeat_at, next_event_seq
            ) VALUES (?, ?, 'suggestion', 'success', ?, ?, ?, ?, ?, 1)
            """,
            (f"process-{suggestion_id}", USER_ID, suggestion_id, *[delivered] * 4),
        )


def _act(
    db_path: Path,
    action_id: str,
    *,
    request: str = ACTION_TODO_PICKUP_REQUEST_TEXT,
    turns: tuple[tuple[str, timedelta], ...],
    suggestion_id: str | None = None,
    replied_to: str | None = None,
    picked_up_todo: str | None = None,
) -> None:
    """An Action with its turns as (status, age), the first one first.

    ``picked_up_todo`` makes it the shape a TODO pickup writes: the TODO as the
    opening assistant message, then Pantaray's fixed request.
    """

    created = format_utc_iso(NOW - turns[0][1])
    message = ActionUserMessageInput(message_id=f"{action_id}-m1", content=request)
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            INSERT INTO agent_actions(
                action_id, user_id, suggestion_id, initial_user_message_id,
                execution_target_json, status, final_output, prompt_name,
                prompt_version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, '{"kind":"scratch"}', 'success', 'done',
                      'action', '1', ?, ?)
            """,
            (action_id, USER_ID, suggestion_id, f"{action_id}-m1", created, created),
        )
        for number, (status, age) in enumerate(turns, start=1):
            at = format_utc_iso(NOW - age)
            connection.execute(
                """
                INSERT INTO processes(
                    process_id, user_id, kind, status, action_id, started_at,
                    updated_at, completed_at, heartbeat_at, next_event_seq
                ) VALUES (?, ?, 'action', ?, ?, ?, ?, ?, ?, 1)
                """,
                (f"{action_id}-p{number}", USER_ID, status, action_id, *[at] * 4),
            )
        first_step = 1
        if replied_to is not None or picked_up_todo is not None:
            connection.execute(
                """
                INSERT INTO agent_action_steps(
                    step_id, action_id, user_id, step_number, local_step_number,
                    short_step_id, step_type, step_name, status, goal_handle,
                    retry_count, prompt_tokens, completion_tokens,
                    llm_response_text, adopted_process_id, source_suggestion_id,
                    started_at, completed_at, created_at
                ) VALUES (?, ?, ?, 1, 1, 'S-1-ASSISTANT', 'assistant_message',
                          'assistant_message', 'success', 'S', 0, 0, 0, ?,
                          ?, ?, ?, ?, ?)
                """,
                (
                    f"{action_id}-s1",
                    action_id,
                    USER_ID,
                    picked_up_todo or "offer",
                    f"{action_id}-p1",
                    replied_to,
                    *[created] * 3,
                ),
            )
            first_step = 2
        connection.execute(
            """
            INSERT INTO agent_action_steps(
                step_id, action_id, user_id, step_number, local_step_number,
                short_step_id, step_type, step_name, status, goal_handle,
                retry_count, prompt_tokens, completion_tokens, user_message_id,
                user_message_json, user_request_text, accepted_sequence,
                adopted_process_id, started_at, completed_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'user_request', ?, 'success',
                      'S', 0, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"{action_id}-s{first_step}",
                action_id,
                USER_ID,
                first_step,
                first_step,
                f"S-{first_step}-USER",
                ACTION_USER_STEP_NAME
                if picked_up_todo is None
                else ACTION_TODO_PICKUP_STEP_NAME,
                message.message_id,
                serialize_action_user_message(message),
                render_action_user_request_text(message),
                first_step,
                f"{action_id}-p1",
                *[created] * 3,
            ),
        )


def _memory_run(
    db_path: Path,
    process_id: str,
    *,
    age: timedelta,
    completed: bool = True,
    looked_back: bool = True,
) -> None:
    started = format_utc_iso(NOW - age)
    with (
        open_memory_catalog_connection(
            db_path=db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
        ) as connection,
        connection,
    ):
        connection.execute(
            """
            INSERT INTO processes(
                process_id, user_id, kind, status, started_at, updated_at,
                heartbeat_at, next_event_seq
            ) VALUES (?, ?, 'memory', ?, ?, ?, ?, 1)
            """,
            (process_id, USER_ID, "success" if completed else "error", *[started] * 3),
        )
        if completed:
            append_memory_update_completed_in_connection(
                connection=connection,
                process_id=process_id,
                published_sources=(),
                created_at=started,
            )
        if completed and looked_back:
            append_memory_outcomes_looked_back_in_connection(
                connection=connection, process_id=process_id, created_at=started
            )


def _load(db_path: Path) -> tuple[DueOutcome, ...]:
    with open_memory_catalog_connection(
        db_path=db_path, busy_timeout_ms=BUSY_TIMEOUT_MS
    ) as connection:
        return load_due_outcomes(
            connection, user_id=USER_ID, enqueued_at=format_utc_iso(NOW)
        )


def _due(db_path: Path) -> list[str]:
    return [item.item_id for item in _load(db_path)]


def _record(db_path: Path, *statuses: OutcomeStatus, age: timedelta) -> None:
    with sqlite3.connect(db_path) as connection:
        record_outcome_statuses_in_connection(
            connection,
            user_id=USER_ID,
            statuses=statuses,
            recorded_at=format_utc_iso(NOW - age),
        )


def test_with_no_completed_run_each_open_items_latest_moment_is_due(
    tmp_path: Path,
) -> None:
    db_path = _database(tmp_path)
    # Their latest checkpoints, day 60, fell 16 and 14 days ago.
    _deliver(db_path, "older", age=timedelta(days=76))
    _deliver(db_path, "a", age=timedelta(days=74))
    _deliver(db_path, "not-shown", age=timedelta(days=8), has_suggestion=0)
    _deliver(db_path, "b", age=timedelta(days=2))
    _deliver(db_path, "not-yet", age=timedelta(hours=20))

    assert _due(db_path) == ["older", "a", "b"]


def test_a_settled_item_is_never_due_and_an_open_one_comes_back_by_its_time(
    tmp_path: Path,
) -> None:
    db_path = _database(tmp_path)
    _memory_run(db_path, "process-done", age=timedelta(days=2))
    for suggestion_id in ("settled", "known-by-now", "known-later", "unrecorded"):
        _deliver(db_path, suggestion_id, age=timedelta(days=31))
    _act(db_path, "settled-action", turns=(("completed", timedelta(days=31)),))
    expected_by = format_utc_iso(NOW - timedelta(days=1))
    _record(
        db_path,
        OutcomeStatus(kind="suggestion", item_id="settled", expected_by=None),
        OutcomeStatus(kind="action", item_id="settled-action", expected_by=None),
        OutcomeStatus(
            kind="suggestion", item_id="known-later", expected_by=expected_by
        ),
        age=timedelta(days=25),
    )
    # Recording again replaces the status; it is not added beside it.
    later = format_utc_iso(NOW - timedelta(hours=6))
    _record(
        db_path,
        OutcomeStatus(kind="suggestion", item_id="known-later", expected_by=later),
        OutcomeStatus(
            kind="suggestion", item_id="known-by-now", expected_by=expected_by
        ),
        age=timedelta(days=24),
    )

    due = _load(db_path)

    # Day 30 fell a day ago for each; a settled one is not looked back on.
    assert [(item.item_id, item.expected_by) for item in due] == [
        ("known-by-now", expected_by),
        ("unrecorded", None),
        ("known-later", later),
    ]
    _memory_run(db_path, "process-next", age=timedelta(hours=12))
    # Past the checkpoint, an open item stays due by its passed time alone.
    assert _due(db_path) == ["known-by-now", "known-later"]


def test_a_passed_time_left_out_by_the_cap_or_a_failed_look_back_comes_back(
    tmp_path: Path,
) -> None:
    db_path = _database(tmp_path)
    _memory_run(db_path, "process-before", age=timedelta(days=3))
    passed = [f"s-{index}" for index in range(MAX_OUTCOMES_PER_RUN + 1)]
    # Their latest checkpoint, day 210, fell before that run: only their
    # passed times make them due.
    for index, suggestion_id in enumerate(passed):
        _deliver(db_path, suggestion_id, age=timedelta(days=215 + index))
    _record(
        db_path,
        *(
            OutcomeStatus(
                kind="suggestion",
                item_id=suggestion_id,
                expected_by=format_utc_iso(NOW - timedelta(days=2, hours=index)),
            )
            for index, suggestion_id in enumerate(passed)
        ),
        age=timedelta(days=100),
    )

    # The earliest passed times first: all but s-0.
    assert _due(db_path) == passed[:0:-1]

    # That run settles those it saw; s-0 was beyond the cap.
    _memory_run(db_path, "process-capped", age=timedelta(days=1))
    _record(
        db_path,
        *(
            OutcomeStatus(kind="suggestion", item_id=suggestion_id, expected_by=None)
            for suggestion_id in passed[1:]
        ),
        age=timedelta(days=1),
    )
    assert _due(db_path) == ["s-0"]

    # A look-back that failed completes its run with nothing recorded.
    _memory_run(db_path, "process-failed-look-back", age=timedelta(hours=1))
    assert _due(db_path) == ["s-0"]


def test_a_status_for_an_item_deleted_since_it_was_due_is_not_recorded(
    tmp_path: Path,
) -> None:
    db_path = _database(tmp_path)

    _record(
        db_path,
        OutcomeStatus(kind="action", item_id="deleted", expected_by=None),
        age=timedelta(0),
    )

    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM help_outcome_states"
        ).fetchone() == (0,)


def test_the_range_starts_at_the_last_run_whose_look_back_ended(
    tmp_path: Path,
) -> None:
    db_path = _database(tmp_path)
    _memory_run(db_path, "process-done", age=timedelta(days=3))
    # A failed run showed nothing, one that stopped after its update before
    # its look-back ended recorded nothing, and one enqueued after this run is
    # not before it: none moves the start.
    _memory_run(db_path, "process-failed", age=timedelta(days=2), completed=False)
    _memory_run(db_path, "process-stopped", age=timedelta(days=1), looked_back=False)
    _memory_run(db_path, "process-later", age=-timedelta(hours=1))
    # Its 1-day checkpoint fell 4 days ago, before the last completed run.
    _deliver(db_path, "seen", age=timedelta(days=5))
    # 2.5 days ago: after the completed run, before the failed one.
    _deliver(db_path, "after-done", age=timedelta(days=3, hours=12))
    _deliver(db_path, "seven", age=timedelta(days=9))

    assert _due(db_path) == ["after-done", "seven"]


def test_at_most_the_cap_are_due_the_earliest_first(tmp_path: Path) -> None:
    db_path = _database(tmp_path)
    count = MAX_OUTCOMES_PER_RUN + 2
    # Delivered an hour apart from 26 hours ago, out of order; each is due a
    # day after.
    ages = [26 + index * 7 % count for index in range(count)]
    for hours in ages:
        _deliver(db_path, f"s-{hours}", age=timedelta(hours=hours))

    assert _due(db_path) == [
        f"s-{hours}" for hours in sorted(ages, reverse=True)[:MAX_OUTCOMES_PER_RUN]
    ]


def test_an_action_is_due_from_its_first_completed_turn_with_what_was_asked(
    tmp_path: Path,
) -> None:
    db_path = _database(tmp_path)
    _deliver(
        db_path,
        "s-offer",
        age=timedelta(days=9),
        summary="### Why This Suggestion\nSlow reviews.\n"
        "### Signs It Worked\nReviews close within two days, within a week.\n",
        contract="action_offer",
    )
    _deliver(db_path, "s-note", age=timedelta(days=9))
    _act(
        db_path,
        "taken-up",
        request="Draft the review checklist.",
        suggestion_id="s-offer",
        turns=(("completed", timedelta(days=8, hours=12)),),
    )
    _act(
        db_path,
        "replied",
        request="Who owns this?",
        replied_to="s-note",
        turns=(("completed", timedelta(days=8)),),
    )
    # Its first turn failed; the request was answered by the second, and a
    # later follow-up turn does not move its delivery.
    _act(
        db_path,
        "own",
        request="Summarize the contract.",
        turns=(
            ("failed", timedelta(days=9)),
            ("completed", timedelta(days=7, hours=12)),
            ("completed", timedelta(days=1)),
        ),
    )

    due = _load(db_path)

    assert [(item.kind, item.item_id, item.source_suggestion_id) for item in due] == [
        ("suggestion", "s-note", None),
        ("suggestion", "s-offer", None),
        ("action", "taken-up", "s-offer"),
        ("action", "replied", "s-note"),
        ("action", "own", None),
    ]
    expectations = {item.item_id: item.expectation for item in due}
    assert expectations["s-offer"] == (
        "### Why This Suggestion\nSlow reviews.\n"
        "### Signs It Worked\nReviews close within two days, within a week."
    )
    assert expectations["s-note"] == ""
    assert expectations["own"] == "Summarize the contract."


def test_a_picked_up_todo_is_looked_back_on_by_the_todo_not_its_request(
    tmp_path: Path,
) -> None:
    db_path = _database(tmp_path)
    _deliver(db_path, "s-note", age=timedelta(days=9))
    _act(
        db_path,
        "replied",
        request="Who owns this?",
        replied_to="s-note",
        turns=(("completed", timedelta(days=8)),),
    )
    _act(
        db_path,
        "picked-up",
        picked_up_todo="Draft the weekly report",
        turns=(("completed", timedelta(days=8)),),
    )

    expectations = {
        item.item_id: item.expectation
        for item in _load(db_path)
        if item.kind == "action"
    }

    # A reply keeps the user's own words; its Suggestion is read beside it.
    assert expectations == {
        "replied": "Who owns this?",
        "picked-up": "Draft the weekly report",
    }

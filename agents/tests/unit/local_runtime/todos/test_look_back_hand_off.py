"""A look-back hands its next step to the work of a due item, once per
checkpoint, never into a running turn, and keeps an item whose step was not
sent due."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from pantaray_agents.local_runtime.runtime.action_message_models import (
    ACTION_LOOK_BACK_REQUEST_NOTE,
    ACTION_LOOK_BACK_STEP_NAME,
)
from pantaray_agents.local_runtime.runtime.help_outcome_hand_off import (
    continuable_work,
    hand_off_next_step,
    statuses_after_hand_off,
)
from pantaray_agents.local_runtime.runtime.help_outcomes import (
    DueKind,
    DueOutcome,
    NextStepHandOff,
    OutcomeStatus,
    outcome_due_at,
)

from .store_support import USER, T, execute, seed_action
from .test_look_back_turn import (  # noqa: F401  (the clock fixture)
    _fixed_clock,
    look_back_steps,
    started_work,
)

TODAY = "2026-11-04"

CHECKPOINT = "2026-11-03T00:00:00.000Z"
HAND_OFF = NextStepHandOff(
    item_id="",
    goal="Have the renewal quote ready for Friday's call.",
    criteria="Procurement compares unit price per seat (mail of 2026-11-02).",
    facts="45 seats from January (the signed order form).",
    not_to_use="The 10% discount: never confirmed.",
    deliverable="A one-page quote draft with the per-seat price.",
    due=date(2026, 11, 6),
)


def _item(
    item_id: str, kind: DueKind = "action", due_at: str = CHECKPOINT
) -> DueOutcome:
    return DueOutcome(
        kind=kind,
        item_id=item_id,
        delivered_at=T,
        expectation="",
        source_suggestion_id=None,
        expected_by=None,
        due_at=due_at,
    )


def _hand_off(db: Path, item: DueOutcome) -> str:
    return hand_off_next_step(
        db_path=db,
        busy_timeout_ms=1_000,
        user_id=USER,
        item=item,
        hand_off=HAND_OFF,
    )


def _connect(db: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    return connection


def _continuable(db: Path, *items: DueOutcome) -> dict[str, str]:
    with closing(_connect(db)) as connection:
        found = continuable_work(connection, user_id=USER, due=items, today=TODAY)
    return {item_id: work.action_id for item_id, work in found.items()}


def test_a_step_goes_once_per_checkpoint_and_never_into_a_running_turn(
    db: Path,
) -> None:
    # Catches a step sent twice when a run is taken again after a crash, and
    # one queued behind, or sent into, a turn that is still running.
    _todo_id, action_id = started_work(db)
    item = _item(action_id)

    assert _continuable(db, item) == {action_id: action_id}
    assert _hand_off(db, item) == "sent"
    assert _hand_off(db, item) == "already_sent"
    # The next checkpoint's step while the first one's turn is still queued.
    assert _hand_off(db, _item(action_id, due_at="2026-11-10T00:00:00.000Z")) == "busy"

    with closing(_connect(db)) as connection:
        (sent,) = connection.execute(
            "SELECT user_request_text FROM agent_action_steps WHERE step_name = ?",
            (ACTION_LOOK_BACK_STEP_NAME,),
        ).fetchone()
    assert HAND_OFF.goal in sent and HAND_OFF.not_to_use in sent
    assert "2026-11-06" in sent and sent.endswith(ACTION_LOOK_BACK_REQUEST_NOTE)
    with closing(_connect(db)) as connection:
        found = continuable_work(connection, user_id=USER, due=(item,), today=TODAY)
        queued = connection.execute(
            "SELECT COUNT(*) FROM jobs WHERE job_type = 'execute_action' "
            "AND status = 'queued'"
        ).fetchone()
    # The next look-back sees what was handed on, without Pantaray's note.
    last = found[action_id].last_hand_off
    assert last is not None and last.message.endswith(
        f"{HAND_OFF.due.isoformat()} (the user's local date)"
    )
    assert tuple(queued) == (1,)


def test_a_step_is_not_handed_to_work_the_user_has_closed(db: Path) -> None:
    # Catches a look-back offered, or sending, a step for a finished TODO.
    _todo_id, action_id = started_work(db)
    execute(db, f"UPDATE todo_items SET checked_by = 'user', checked_at = '{T}'")
    item = _item(action_id)

    assert _continuable(db, item) == {}
    assert _hand_off(db, item) == "not_continuable"
    assert look_back_steps(db) == 0


def test_a_suggestion_goes_to_the_work_that_took_it_up_and_never_starts_one(
    db: Path,
) -> None:
    # Catches a step that opens a conversation for a suggestion the user has
    # not taken up, and one that misses the conversation that accepted it.
    seed_action(db, "accepted", message_id="m-1", suggestion_id="s-accepted")
    execute(
        db,
        f"""INSERT INTO todo_items(todo_id, user_id, text, author, origin_kind,
              suggestion_id, starts_on, created_at)
            VALUES ('todo-s', '{USER}', 'Send the quote', 'ai', 'suggestion',
                    's-accepted', '2026-11-02', '{T}')""",
    )
    with closing(sqlite3.connect(db)) as connection:
        before = connection.execute("SELECT COUNT(*) FROM agent_actions").fetchone()

    assert _continuable(
        db, _item("s-accepted", "suggestion"), _item("s-untaken", "suggestion")
    ) == {"s-accepted": "accepted"}
    assert _hand_off(db, _item("s-untaken", "suggestion")) == "not_continuable"
    with closing(sqlite3.connect(db)) as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM agent_actions").fetchone()
            == before
        )


def test_an_item_whose_step_was_not_sent_comes_due_again(db: Path) -> None:
    # Catches a step lost for good when the work was busy or the send failed:
    # the item, recorded as settled or open for weeks, never came back.
    item = _item("a-1")
    statuses = (
        OutcomeStatus(kind="action", item_id="a-1", expected_by=None),
        OutcomeStatus(kind="action", item_id="a-2", expected_by=None),
    )
    now = datetime(2026, 11, 4, 3, 0, tzinfo=UTC)

    for result in ("sent", "already_sent", "not_continuable"):
        assert (
            statuses_after_hand_off(statuses, item=item, result=result, now=now)
            == statuses
        )
    for result in ("busy", "failed"):
        kept = statuses_after_hand_off(statuses, item=item, result=result, now=now)
        assert kept == (
            OutcomeStatus(
                kind="action", item_id="a-1", expected_by="2026-11-05T03:00:00.000Z"
            ),
            statuses[1],
        )
        # Open with its time a day on, it is due in the next run after that.
        assert outcome_due_at(
            delivered_at=now - timedelta(days=40),
            expected_by=now + timedelta(days=1),
            after=now + timedelta(hours=20),
            through=now + timedelta(days=1, hours=1),
        ) == now + timedelta(days=1)
